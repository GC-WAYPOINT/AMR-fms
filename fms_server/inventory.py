"""재고 — 자재(item)·컨테이너(container) 등록과 초기 배치 (FR-A-24).

업무 DB(`fms.db`)의 `item`·`container`·`inventory_log` 테이블을 쓴다 (스키마 원본 `sql/Data.sql`).

- 자재: 자재 코드(`item_code`)와 이름. 코드는 전체에서 유일하고 현장과 무관하다.
- 컨테이너: 로봇이 싣는 단위(박스·카트). `container_id` 가 로봇 action 의 payload_id 다.
  현장(`site_id`)에 속하고, 처음에는 그 현장의 보관 슬롯(location `type=storage`)에 놓는다.
  자재가 없으면 빈 컨테이너(`EMPTY`, 수량 0), 있으면 `STORED` 로 등록한다.
- 일괄 등록: CSV(`container_id, item_code, qty, location`)와 같은 행 목록을 받아 행마다 검사하고,
  하나라도 틀리면 아무것도 넣지 않는다 (`InventoryRowsError.errors` 에 행 번호·원인).
  등록한 컨테이너마다 `inventory_log` 에 REGISTER 를 남긴다.
- 잠금 (FN-21, 미션 분해 FR-S-18): 컨테이너는 `container.reserved_mission_id`, 빈 슬롯은 `slot_lock` 행.
  조건부 UPDATE·INSERT 한 트랜잭션으로 잡고, 하나라도 이미 잡혀 있으면 전부 되돌리고 False.
  잠그거나 풀 때 컨테이너마다 `inventory_log` 에 LOCK·UNLOCK 을 남긴다 (슬롯 잠금은 컨테이너가 없어 행이 없다).
- 추적 (FN-26, FR-S-19): PICK·DROP 완료 보고로 위치(location ↔ 로봇)·상태를 바꾸고 PICK·DROP 이력을 남긴다.
  같은 보고가 다시 와도 결과가 같다 (이미 그 자리면 아무것도 안 한다). 기록된 위치와 다르면 보고대로 바꾸고
  불일치 내용을 돌려준다 (호출자가 INVENTORY_MISMATCH 경보). DROP 한 자리의 슬롯 잠금을 푼다.
- 보정 (FR-A-25): 실제와 다른 위치·상태를 사유와 함께 고치고 ADJUST 이력(사용자·사유)을 남긴다.
  미션에 잠겼거나 이동 중(`IN_TRANSIT`)이면 거부(ERR-4014), 옮길 자리에 다른 컨테이너가 있거나 다른 미션이
  잡은 자리면 거부(ERR-4015). 이력 조회는 `list_logs`.

보관 슬롯 판별에 쓰는 location 은 JSON 저장소(`locations.json`)에 있다. 락 순서
(`… -> LocationStore._lock -> AppDb.lock`)를 지키려고 호출자가 location 목록을 먼저 읽어 넘기고,
여기서는 DB 트랜잭션 안에서 다른 락을 잡지 않는다.
"""
from __future__ import annotations

import re
import sqlite3
from dataclasses import dataclass
from typing import Iterable, Optional

from common.map_annotations import LocationType
from fms_server.appdb import AppDb

ITEM_CODE_MAX = 64
ITEM_NAME_MAX = 128
# payload_id 로 로봇에 그대로 나가므로 문자 종류를 제한한다.
CONTAINER_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$")
STATUSES = ("STORED", "IN_TRANSIT", "AT_STATION", "EMPTY", "HOLD")
LOG_EVENTS = ("REGISTER", "PICK", "DROP", "ADJUST", "LOCK", "UNLOCK")
PAGE_SIZE_MAX = 100
REGISTER_ROWS_MAX = 5000
STORAGE = LocationType.STORAGE.value
STATION = LocationType.STATION.value
PLACE_TYPES = (STORAGE, STATION, LocationType.BUFFER.value)   # 컨테이너를 둘 수 있는 location 용도 (보정)


class InventoryError(Exception):
    """요청이 잘못됨 (HTTP 422)."""


class InventoryNotFound(InventoryError):
    """없는 컨테이너 (404)."""


class InventoryConflict(InventoryError):
    """이미 있는 자재 코드 등 (HTTP 409)."""


class InventoryRowsError(InventoryError):
    """일괄 등록의 행 오류. 하나라도 있으면 전체를 취소한다 (HTTP 422, errors 목록)."""

    def __init__(self, errors: list[dict]) -> None:
        super().__init__(f"등록할 수 없는 행 {len(errors)}개")
        self.errors = errors


@dataclass
class ContainerRow:
    """일괄 등록의 한 행 (CSV 한 줄). row 는 화면에 보여 줄 1부터 시작하는 번호."""

    row: int
    container_id: str
    item_code: Optional[str]
    qty: int
    location: str


def _text(value) -> str:
    return "" if value is None else str(value).strip()


class InventoryStore:
    def __init__(self, db: AppDb) -> None:
        self._db = db

    # -- 자재 ----------------------------------------------------------------

    def create_item(self, item_code: str, name: str) -> dict:
        code, name = _text(item_code), _text(name)
        if not code or len(code) > ITEM_CODE_MAX or any(c.isspace() for c in code):
            raise InventoryError(f"자재 코드는 공백 없이 1~{ITEM_CODE_MAX}자여야 한다: {item_code!r}")
        if not name or len(name) > ITEM_NAME_MAX:
            raise InventoryError(f"자재 이름은 1~{ITEM_NAME_MAX}자여야 한다")
        try:
            with self._db.transaction() as conn:
                cur = conn.execute("INSERT INTO item (item_code, name) VALUES (?, ?)", (code, name))
                item_id = cur.lastrowid
        except sqlite3.IntegrityError:
            raise InventoryConflict(f"이미 등록된 자재 코드: {code}") from None
        return self.get_item(item_id)

    def get_item(self, item_id: int) -> dict:
        rows = self._db.query("SELECT item_id, item_code, name, created_at FROM item WHERE item_id = ?", (item_id,))
        return dict(rows[0])

    def list_items(self, *, with_stock: bool = False, site_id: Optional[str] = None) -> list[dict]:
        """자재 목록. with_stock 이면 컨테이너 수량 합을 상태별로 붙인다 (site_id 를 주면 그 현장만).

        stored: 보관 슬롯에 있는 수량(STORED), locked: 그중 미션에 잠긴 수량, at_station: 스테이션에 있는 수량.
        """
        items = [dict(r) for r in self._db.query(
            "SELECT item_id, item_code, name, created_at FROM item ORDER BY item_code")]
        if not with_stock:
            return items
        where, params = "", []
        if site_id is not None:
            where, params = "WHERE site_id = ?", [site_id]
        stock = {r["item_id"]: r for r in self._db.query(
            f"""SELECT item_id,
                       SUM(CASE WHEN status = 'STORED' THEN qty ELSE 0 END) AS stored,
                       SUM(CASE WHEN status = 'STORED' AND reserved_mission_id IS NOT NULL THEN qty ELSE 0 END) AS locked,
                       SUM(CASE WHEN status = 'AT_STATION' THEN qty ELSE 0 END) AS at_station
                FROM container {where} GROUP BY item_id""", params)}
        for item in items:
            s = stock.get(item["item_id"])
            item["stored"] = s["stored"] if s else 0
            item["locked"] = s["locked"] if s else 0
            item["at_station"] = s["at_station"] if s else 0
        return items

    # -- 컨테이너 조회 ---------------------------------------------------------

    def list_containers(self, site_id: str, *, page: int = 1, size: int = 20,
                        item_code: Optional[str] = None, location_id: Optional[str] = None,
                        robot_id: Optional[str] = None, status: Optional[str] = None,
                        locked: Optional[bool] = None) -> dict:
        """현장의 컨테이너 목록 (페이지). robot_id='*' 는 로봇에 실린 것 전부."""
        if page < 1:
            raise InventoryError("page 는 1 이상이어야 한다")
        if not 1 <= size <= PAGE_SIZE_MAX:
            raise InventoryError(f"size 는 1~{PAGE_SIZE_MAX} 여야 한다")
        if status is not None and status not in STATUSES:
            raise InventoryError(f"알 수 없는 상태: {status} (가능: {', '.join(STATUSES)})")
        where, params = ["c.site_id = ?"], [site_id]
        if item_code:
            where.append("i.item_code = ?"); params.append(item_code)
        if location_id:
            where.append("c.location_id = ?"); params.append(location_id)
        if robot_id == "*":
            where.append("c.robot_id IS NOT NULL")
        elif robot_id:
            where.append("c.robot_id = ?"); params.append(robot_id)
        if status:
            where.append("c.status = ?"); params.append(status)
        if locked is not None:
            where.append("c.reserved_mission_id IS NOT NULL" if locked else "c.reserved_mission_id IS NULL")
        clause = " AND ".join(where)
        base = f"FROM container c LEFT JOIN item i ON i.item_id = c.item_id WHERE {clause}"
        with self._db.lock:
            total = self._db.query(f"SELECT COUNT(*) {base}", params)[0][0]
            rows = self._db.query(
                f"""SELECT c.container_id, i.item_code, c.qty, c.location_id, c.robot_id, c.status,
                           c.reserved_mission_id, c.created_at, c.updated_at
                    {base} ORDER BY c.container_id LIMIT ? OFFSET ?""",
                [*params, size, (page - 1) * size])
        return {"items": [dict(r) for r in rows], "page": page, "size": size, "total": total}

    # -- 컨테이너 등록 · 초기 배치 -----------------------------------------------

    def register_containers(self, site_id: str, rows: Iterable[ContainerRow],
                            locations: dict[str, str], *, user_id: Optional[int] = None) -> int:
        """컨테이너를 일괄 등록한다. 하나라도 틀리면 전부 취소하고 InventoryRowsError.

        locations: 이 현장의 location 이름 -> type (호출자가 LocationStore 에서 미리 읽는다).
        검사: container_id 형식·중복, 자재 존재, 수량, 보관 슬롯 용도, 빈 슬롯 (DB 와 같은 요청 안 모두).
        """
        rows = list(rows)
        if not rows:
            raise InventoryError("등록할 컨테이너가 없다")
        if len(rows) > REGISTER_ROWS_MAX:
            raise InventoryError(f"한 번에 {REGISTER_ROWS_MAX}개까지 등록할 수 있다")
        with self._db.transaction() as conn:
            items = {r["item_code"]: r["item_id"] for r in conn.execute("SELECT item_id, item_code FROM item")}
            ids = [_text(r.container_id) for r in rows]
            marks = ",".join("?" * len(ids))
            existing = {r[0] for r in conn.execute(
                f"SELECT container_id FROM container WHERE container_id IN ({marks})", ids)}
            occupied = {r[0] for r in conn.execute(
                "SELECT location_id FROM container WHERE site_id = ? AND location_id IS NOT NULL", (site_id,))}
            slot_locked = {r[0] for r in conn.execute(
                "SELECT location_id FROM slot_lock WHERE site_id = ?", (site_id,))}
            errors: list[dict] = []
            seen_ids: set[str] = set()
            seen_slots: set[str] = set()
            values = []
            for r in rows:
                reasons = []
                cid, code, loc = _text(r.container_id), _text(r.item_code), _text(r.location)
                if not CONTAINER_ID_RE.match(cid):
                    reasons.append("container_id 는 영문·숫자로 시작하고 영문·숫자·_.- 로 1~64자여야 한다")
                elif cid in existing:
                    reasons.append(f"이미 등록된 컨테이너: {cid}")
                elif cid in seen_ids:
                    reasons.append(f"같은 요청에 컨테이너 {cid} 가 두 번 있다")
                seen_ids.add(cid)
                item_id = None
                if code:
                    item_id = items.get(code)
                    if item_id is None:
                        reasons.append(f"등록되지 않은 자재 코드: {code}")
                qty = r.qty
                if isinstance(qty, bool) or not isinstance(qty, int) or qty < 0:
                    reasons.append("수량은 0 이상의 정수여야 한다")
                elif code and qty < 1:
                    reasons.append("자재가 있으면 수량은 1 이상이어야 한다")
                elif not code and qty != 0:
                    reasons.append("자재가 없는 빈 컨테이너의 수량은 0 이어야 한다")
                if not loc:
                    reasons.append("location 이 비었다")
                elif loc not in locations:
                    reasons.append(f"현장에 없는 location: {loc}")
                elif locations[loc] != STORAGE:
                    reasons.append(f"{loc} 은 보관 슬롯(storage)이 아니다 (용도 {locations[loc]})")
                elif loc in occupied:
                    reasons.append(f"이미 컨테이너가 있는 슬롯: {loc}")
                elif loc in slot_locked:
                    reasons.append(f"미션이 잠근 슬롯: {loc}")
                elif loc in seen_slots:
                    reasons.append(f"같은 요청에 슬롯 {loc} 이 두 번 있다")
                seen_slots.add(loc)
                if reasons:
                    errors.append({"row": r.row, "container_id": cid, "reason": "; ".join(reasons)})
                    continue
                values.append((cid, site_id, item_id, qty, "STORED" if item_id else "EMPTY", loc))
            if errors:
                raise InventoryRowsError(errors)
            conn.executemany(
                "INSERT INTO container (container_id, site_id, item_id, qty, status, location_id) VALUES (?, ?, ?, ?, ?, ?)",
                values)
            conn.executemany(
                "INSERT INTO inventory_log (container_id, event, to_place, user_id) VALUES (?, 'REGISTER', ?, ?)",
                [(v[0], v[5], user_id) for v in values])
        return len(values)

    # -- 잠금 (FN-21) -----------------------------------------------------------

    def lock(self, mission_id: int, site_id: str, containers: Iterable[str] = (),
             slots: Iterable[str] = ()) -> bool:
        """컨테이너·빈 슬롯을 미션에 잠근다. 하나라도 이미 잡혀 있으면 아무것도 잠그지 않고 False.

        조건부 갱신(`reserved_mission_id IS NULL`)과 slot_lock 의 PRIMARY KEY 로 원자적으로 잡는다.
        """
        containers, slots = list(containers), list(slots)   # 두 번 돈다 (잠금·이력)
        try:
            with self._db.transaction() as conn:
                for cid in containers:
                    cur = conn.execute(
                        "UPDATE container SET reserved_mission_id = ?"
                        " WHERE container_id = ? AND site_id = ? AND reserved_mission_id IS NULL",
                        (mission_id, cid, site_id))
                    if cur.rowcount != 1:
                        raise _LockTaken(cid)
                for slot in slots:
                    cur = conn.execute(
                        "INSERT OR IGNORE INTO slot_lock (site_id, location_id, mission_id) VALUES (?, ?, ?)",
                        (site_id, slot, mission_id))
                    if cur.rowcount != 1:
                        raise _LockTaken(slot)
                conn.executemany("INSERT INTO inventory_log (container_id, event, reason) VALUES (?, 'LOCK', ?)",
                                 [(cid, f"미션 {mission_id}") for cid in containers])
        except _LockTaken:
            return False
        return True

    def unlock(self, mission_id: int, conn: Optional[sqlite3.Connection] = None) -> None:
        """미션이 잡은 컨테이너·슬롯을 모두 푼다. conn 을 주면 호출자의 트랜잭션 안에서 한다 (미션 종료와 함께)."""
        if conn is None:
            with self._db.transaction() as own:
                self.unlock(mission_id, own)
            return
        held = [r[0] for r in conn.execute(
            "SELECT container_id FROM container WHERE reserved_mission_id = ?", (mission_id,))]
        conn.execute("UPDATE container SET reserved_mission_id = NULL WHERE reserved_mission_id = ?", (mission_id,))
        conn.execute("DELETE FROM slot_lock WHERE mission_id = ?", (mission_id,))
        conn.executemany("INSERT INTO inventory_log (container_id, event, reason) VALUES (?, 'UNLOCK', ?)",
                         [(cid, f"미션 {mission_id}") for cid in held])

    # -- 추적 (FN-26) -----------------------------------------------------------

    def apply_pick(self, site_id: str, container_id: str, robot_id: str, location: Optional[str],
                   job_id: Optional[str] = None) -> Optional[str]:
        """로봇이 location 에서 컨테이너를 들었다. 불일치면 그 설명을, 아니면 None. 모르는 컨테이너도 설명을 돌려준다."""
        with self._db.transaction() as conn:
            row = conn.execute("SELECT location_id, robot_id FROM container WHERE container_id = ? AND site_id = ?",
                               (container_id, site_id)).fetchone()
            if row is None:
                return f"등록되지 않은 컨테이너 {container_id} 를 {robot_id} 가 {location} 에서 들었다"
            here, carrier = row
            if carrier == robot_id:
                return None   # 같은 보고를 다시 받았다
            mismatch = None
            if here != location:
                mismatch = (f"{container_id} 기록 위치 {here or carrier} 이나 {robot_id} 가 {location} 에서 들었다")
            conn.execute("UPDATE container SET location_id = NULL, robot_id = ?, status = 'IN_TRANSIT'"
                         " WHERE container_id = ?", (robot_id, container_id))
            conn.execute("INSERT INTO inventory_log (container_id, event, from_place, to_place, job_id, reason)"
                         " VALUES (?, 'PICK', ?, ?, ?, ?)", (container_id, here or carrier, robot_id, job_id, mismatch))
            return mismatch

    def apply_drop(self, site_id: str, container_id: str, robot_id: str, location: str, location_type: str,
                   job_id: Optional[str] = None) -> Optional[str]:
        """로봇이 컨테이너를 location 에 내려놓았다. 스테이션이면 AT_STATION, 그 밖에는 자재가 있으면 STORED·없으면 EMPTY.
        그 자리의 슬롯 잠금을 푼다. 불일치면 그 설명을, 아니면 None."""
        with self._db.transaction() as conn:
            row = conn.execute("SELECT location_id, robot_id, item_id, qty FROM container"
                               " WHERE container_id = ? AND site_id = ?", (container_id, site_id)).fetchone()
            if row is None:
                return f"등록되지 않은 컨테이너 {container_id} 를 {robot_id} 가 {location} 에 내려놓았다"
            here, carrier, item_id, qty = row
            if here == location and carrier is None:
                return None   # 같은 보고를 다시 받았다
            mismatch = None
            if carrier != robot_id:
                mismatch = f"{container_id} 기록 위치 {here or carrier} 이나 {robot_id} 가 {location} 에 내려놓았다"
            occupant = conn.execute("SELECT container_id FROM container WHERE site_id = ? AND location_id = ?"
                                    " AND container_id != ?", (site_id, location, container_id)).fetchone()
            if occupant is not None:
                extra = f"{location} 에 이미 {occupant[0]} 가 기록돼 있다"
                mismatch = f"{mismatch}; {extra}" if mismatch else extra
            if location_type == STATION:
                status = "AT_STATION"
            else:
                status = "STORED" if item_id is not None and qty > 0 else "EMPTY"
            conn.execute("UPDATE container SET location_id = ?, robot_id = NULL, status = ? WHERE container_id = ?",
                         (location, status, container_id))
            conn.execute("DELETE FROM slot_lock WHERE site_id = ? AND location_id = ?", (site_id, location))
            conn.execute("INSERT INTO inventory_log (container_id, event, from_place, to_place, job_id, reason)"
                         " VALUES (?, 'DROP', ?, ?, ?, ?)", (container_id, here or carrier, location, job_id, mismatch))
            return mismatch


    # -- 보정 · 이력 (FR-A-25) -------------------------------------------------

    def adjust(self, site_id: str, container_id: str, *, location: Optional[str] = None,
               status: Optional[str] = None, reason: str = "", user_id: Optional[int] = None,
               location_types: Optional[dict[str, str]] = None) -> dict:
        """위치·상태를 고친다. location_types 는 호출자가 먼저 읽은 현장 location {이름: 용도}.
        돌려주는 값: {container, log_id, from, to}."""
        reason = (reason or "").strip()
        if not reason:
            raise InventoryError("보정 사유가 필요하다")
        if len(reason) > 500:
            raise InventoryError("보정 사유는 500자 이하")
        if location is None and status is None:
            raise InventoryError("고칠 위치나 상태가 필요하다")
        if status is not None and status not in STATUSES:
            raise InventoryError(f"알 수 없는 상태: {status} (가능: {', '.join(STATUSES)})")
        if status == "IN_TRANSIT":
            raise InventoryError("이동 중(IN_TRANSIT)으로는 보정할 수 없다 (로봇 보고로만 바뀐다)")
        types = location_types or {}
        if location is not None and location not in types:
            raise InventoryError(f"현장에 없는 location: {location}")
        if location is not None and types[location] not in PLACE_TYPES:
            raise InventoryError(f"{location} 은 컨테이너를 두는 자리가 아니다 (용도 {types[location]})")
        with self._db.transaction() as conn:
            row = conn.execute("SELECT location_id, robot_id, item_id, qty, status, reserved_mission_id FROM container"
                               " WHERE container_id = ? AND site_id = ?", (container_id, site_id)).fetchone()
            if row is None:
                raise InventoryNotFound(f"컨테이너 {container_id} 없음")
            here, carrier, item_id, qty, old_status, mission_id = row
            if mission_id is not None:
                raise InventoryConflict(f"{container_id} 은 미션 {mission_id} 에 잠겨 있어 보정할 수 없다")
            if old_status == "IN_TRANSIT":
                raise InventoryConflict(f"{container_id} 은 이동 중이라 보정할 수 없다")
            target = location if location is not None else here
            if target is None:
                raise InventoryError(f"{container_id} 은 로봇 {carrier} 위에 있다 — 내려놓은 위치를 지정해야 한다")
            if location is not None and location != here:
                occupant = conn.execute("SELECT container_id FROM container WHERE site_id = ? AND location_id = ?"
                                        " AND container_id != ?", (site_id, location, container_id)).fetchone()
                if occupant is not None:
                    raise InventoryConflict(f"{location} 에 이미 {occupant[0]} 가 있다")
                lock = conn.execute("SELECT mission_id FROM slot_lock WHERE site_id = ? AND location_id = ?",
                                    (site_id, location)).fetchone()
                if lock is not None:
                    raise InventoryConflict(f"{location} 은 미션 {lock[0]} 이 잡은 자리다")
            if status is None:
                if types.get(target) == STATION:
                    status = "AT_STATION"
                elif old_status == "HOLD" and location is None:
                    status = old_status
                else:
                    status = "STORED" if item_id is not None and qty > 0 else "EMPTY"
            if status == "STORED" and (item_id is None or qty <= 0):
                raise InventoryError("자재가 없는 컨테이너는 STORED 로 둘 수 없다")
            conn.execute("UPDATE container SET location_id = ?, robot_id = NULL, status = ? WHERE container_id = ?",
                         (target, status, container_id))
            before = here or carrier
            log_id = conn.execute(
                "INSERT INTO inventory_log (container_id, event, from_place, to_place, user_id, reason)"
                " VALUES (?, 'ADJUST', ?, ?, ?, ?)",
                (container_id, before, target, user_id,
                 reason if status == old_status else f"{reason} [상태 {old_status}→{status}]")).lastrowid
        return {"log_id": log_id, "from": {"place": before, "status": old_status},
                "to": {"place": target, "status": status}}

    def list_logs(self, site_id: str, *, page: int = 1, size: int = 20, container_id: Optional[str] = None,
                  event: Optional[str] = None, since: Optional[float] = None, until: Optional[float] = None) -> dict:
        """이력 (최신순). 컨테이너 id 는 전체에서 유일해서 container 표로 현장을 거른다."""
        if page < 1 or not 1 <= size <= PAGE_SIZE_MAX:
            raise InventoryError(f"page 는 1 이상, size 는 1~{PAGE_SIZE_MAX}")
        if event is not None and event not in LOG_EVENTS:
            raise InventoryError(f"알 수 없는 이벤트: {event} (가능: {', '.join(LOG_EVENTS)})")
        where, params = ["c.site_id = ?"], [site_id]
        for clause, value in (("l.container_id = ?", container_id), ("l.event = ?", event),
                              ("l.created_at >= ?", since), ("l.created_at < ?", until)):
            if value is not None:
                where.append(clause)
                params.append(value)
        sql = " FROM inventory_log l JOIN container c ON c.container_id = l.container_id WHERE " + " AND ".join(where)
        total = self._db.query("SELECT COUNT(*)" + sql, params)[0][0]
        rows = self._db.query(
            "SELECT l.log_id, l.created_at, l.container_id, l.event, l.from_place, l.to_place, l.job_id, l.user_id,"
            " u.login_id AS user, l.reason" + sql.replace(" WHERE ", " LEFT JOIN user u ON u.user_id = l.user_id WHERE ", 1)
            + " ORDER BY l.log_id DESC LIMIT ? OFFSET ?", [*params, size, (page - 1) * size])
        return {"items": [dict(r) for r in rows], "page": page, "size": size, "total": total}


class _LockTaken(Exception):
    """잠그려는 대상을 다른 미션이 먼저 잡았다 (트랜잭션을 되돌리는 용도)."""

