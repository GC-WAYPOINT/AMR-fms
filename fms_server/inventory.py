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
PAGE_SIZE_MAX = 100
REGISTER_ROWS_MAX = 5000
STORAGE = LocationType.STORAGE.value


class InventoryError(Exception):
    """요청이 잘못됨 (HTTP 422)."""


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
        except _LockTaken:
            return False
        return True

    def unlock(self, mission_id: int) -> None:
        """미션이 잡은 컨테이너·슬롯을 모두 푼다."""
        with self._db.transaction() as conn:
            conn.execute("UPDATE container SET reserved_mission_id = NULL WHERE reserved_mission_id = ?", (mission_id,))
            conn.execute("DELETE FROM slot_lock WHERE mission_id = ?", (mission_id,))


class _LockTaken(Exception):
    """잠그려는 대상을 다른 미션이 먼저 잡았다 (트랜잭션을 되돌리는 용도)."""

