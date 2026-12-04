"""재고 — 자재·컨테이너 등록과 초기 배치 (FR-A-24, API-170~173)."""
from __future__ import annotations

import json
import time
from datetime import datetime, timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from common.map_annotations import LocationType
from fms_server.appdb import AppDb
from fms_server.inventory import (
    ContainerRow, InventoryConflict, InventoryError, InventoryRowsError, InventoryStore,
)
from fms_server.main import app
from fms_server.sites import SiteRegistry
from fms_server.tests.factories import upload_map

VENDOR = Path("maps/641931de9eae7cecb34d5765")
SLOTS = {"S1": "storage", "S2": "storage", "S3": "storage", "ST-1": "station", "C1": "charger"}


@pytest.fixture
def inv(tmp_path):
    db = AppDb(tmp_path)
    store = InventoryStore(db)
    store.create_item("BOLT-M8", "볼트 M8")
    store.create_item("NUT-M8", "너트 M8")
    yield store
    db.close()


def _row(n, cid, code, qty, loc):
    return ContainerRow(row=n, container_id=cid, item_code=code, qty=qty, location=loc)


def _count(store, table):
    return store._db.query(f"SELECT COUNT(*) FROM {table}")[0][0]


# -- 자재 -------------------------------------------------------------------

def test_storage_location_type():
    assert LocationType("storage") is LocationType.STORAGE


def test_create_item_and_duplicate(inv):
    item = inv.create_item("  PIPE-20 ", "배관 20A")
    assert item["item_code"] == "PIPE-20" and item["item_id"] > 0
    with pytest.raises(InventoryConflict):
        inv.create_item("PIPE-20", "다른 이름")
    with pytest.raises(InventoryError):
        inv.create_item("BAD CODE", "공백")
    with pytest.raises(InventoryError):
        inv.create_item("OK", "")
    assert [i["item_code"] for i in inv.list_items()] == ["BOLT-M8", "NUT-M8", "PIPE-20"]


# -- 일괄 등록 ----------------------------------------------------------------

def test_register_sets_status_and_logs(inv):
    n = inv.register_containers("hq", [
        _row(1, "BOX-1", "BOLT-M8", 10, "S1"),
        _row(2, "BOX-2", None, 0, "S2"),
    ], SLOTS)
    assert n == 2
    page = inv.list_containers("hq")
    assert page["total"] == 2
    by_id = {c["container_id"]: c for c in page["items"]}
    assert by_id["BOX-1"]["status"] == "STORED" and by_id["BOX-1"]["item_code"] == "BOLT-M8"
    assert by_id["BOX-1"]["location_id"] == "S1" and by_id["BOX-1"]["robot_id"] is None
    assert by_id["BOX-2"]["status"] == "EMPTY" and by_id["BOX-2"]["item_code"] is None
    logs = inv._db.query("SELECT container_id, event, to_place FROM inventory_log ORDER BY log_id")
    assert [tuple(r) for r in logs] == [("BOX-1", "REGISTER", "S1"), ("BOX-2", "REGISTER", "S2")]


@pytest.mark.parametrize("row, reason", [
    (_row(1, "BOX 1", "BOLT-M8", 1, "S1"), "container_id"),
    (_row(1, "BOX-1", "NOPE", 1, "S1"), "등록되지 않은 자재"),
    (_row(1, "BOX-1", "BOLT-M8", 0, "S1"), "1 이상"),
    (_row(1, "BOX-1", None, 3, "S1"), "0 이어야"),
    (_row(1, "BOX-1", "BOLT-M8", -1, "S1"), "0 이상의 정수"),
    (_row(1, "BOX-1", "BOLT-M8", 1, "없는곳"), "현장에 없는"),
    (_row(1, "BOX-1", "BOLT-M8", 1, "ST-1"), "보관 슬롯"),
    (_row(1, "BOX-1", "BOLT-M8", 1, ""), "비었다"),
])
def test_register_row_errors(inv, row, reason):
    with pytest.raises(InventoryRowsError) as e:
        inv.register_containers("hq", [row], SLOTS)
    assert e.value.errors[0]["row"] == 1 and reason in e.value.errors[0]["reason"]


def test_any_bad_row_cancels_all(inv):
    with pytest.raises(InventoryRowsError) as e:
        inv.register_containers("hq", [
            _row(1, "BOX-1", "BOLT-M8", 5, "S1"),
            _row(2, "BOX-2", "BOLT-M8", 5, "ST-1"),
            _row(3, "BOX-3", "NUT-M8", 5, "S3"),
            _row(4, "BOX-1", "NUT-M8", 5, "S1"),
        ], SLOTS)
    rows = {err["row"]: err["reason"] for err in e.value.errors}
    assert set(rows) == {2, 4}
    assert "두 번" in rows[4]          # 같은 요청 안의 container_id·슬롯 중복
    assert _count(inv, "container") == 0 and _count(inv, "inventory_log") == 0


def test_occupied_slot_and_existing_id_rejected(inv):
    inv.register_containers("hq", [_row(1, "BOX-1", "BOLT-M8", 5, "S1")], SLOTS)
    with pytest.raises(InventoryRowsError) as e:
        inv.register_containers("hq", [_row(1, "BOX-2", "NUT-M8", 1, "S1")], SLOTS)
    assert "이미 컨테이너가 있는 슬롯" in e.value.errors[0]["reason"]
    with pytest.raises(InventoryRowsError) as e:
        inv.register_containers("hq", [_row(1, "BOX-1", "NUT-M8", 1, "S2")], SLOTS)
    assert "이미 등록된 컨테이너" in e.value.errors[0]["reason"]
    # 다른 현장의 같은 이름 슬롯은 따로다
    assert inv.register_containers("lab", [_row(1, "BOX-9", None, 0, "S1")], SLOTS) == 1


def test_list_filters_paging_and_stock(inv):
    inv.register_containers("hq", [
        _row(1, "BOX-1", "BOLT-M8", 10, "S1"),
        _row(2, "BOX-2", "BOLT-M8", 4, "S2"),
        _row(3, "BOX-3", None, 0, "S3"),
    ], SLOTS)
    inv.register_containers("lab", [_row(1, "LAB-1", "BOLT-M8", 7, "S1")], SLOTS)
    with inv._db.transaction() as conn:   # 이동 중·잠김은 아직 등록 API 로 만들 수 없어 직접 넣는다
        conn.execute("UPDATE container SET status='IN_TRANSIT', location_id=NULL, robot_id='AMR-001' WHERE container_id='BOX-2'")

    assert inv.list_containers("hq", item_code="BOLT-M8")["total"] == 2
    assert [c["container_id"] for c in inv.list_containers("hq", robot_id="*")["items"]] == ["BOX-2"]
    assert inv.list_containers("hq", status="EMPTY")["items"][0]["container_id"] == "BOX-3"
    assert inv.list_containers("hq", locked=False)["total"] == 3
    page2 = inv.list_containers("hq", page=2, size=2)
    assert page2["total"] == 3 and [c["container_id"] for c in page2["items"]] == ["BOX-3"]
    with pytest.raises(InventoryError):
        inv.list_containers("hq", size=101)
    with pytest.raises(InventoryError):
        inv.list_containers("hq", status="LOST")

    hq = {i["item_code"]: i for i in inv.list_items(with_stock=True, site_id="hq")}
    assert (hq["BOLT-M8"]["stored"], hq["BOLT-M8"]["locked"], hq["NUT-M8"]["stored"]) == (10, 0, 0)
    assert {i["item_code"]: i["stored"] for i in inv.list_items(with_stock=True)}["BOLT-M8"] == 17


# -- API ----------------------------------------------------------------------

@pytest.fixture
def client(tmp_path):
    with TestClient(app) as c:
        registry = SiteRegistry(tmp_path)
        app.state.sites = registry
        app.state.coordinator._registry = registry
        app.state.broadcaster._registry = registry
        lifespan_db, app.state.db = app.state.db, AppDb(tmp_path)
        try:
            files = [("files", (p.name, p.read_bytes(), "application/octet-stream"))
                     for p in VENDOR.iterdir() if p.is_file()]
            c.post("/api/v1/sites", json={"site_id": "hq", "name": "본사"})
            r = upload_map(c, "/api/v1/sites/hq/maps", {"map_id": "floor-1", "activate": "true"}, files)
            assert r.status_code == 200, r.text
            for name, kind in (("S1", "storage"), ("S2", "storage"), ("ST-1", "station")):
                r = c.post("/api/v1/sites/hq/locations",
                           json={"name": name, "map_id": "floor-1", "x": 1.0, "y": 1.0, "type": kind})
                assert r.status_code == 200 and r.json()["type"] == kind, r.text
            yield c
        finally:
            app.state.db.close()
            app.state.db = lifespan_db


def test_api_items_and_containers(client):
    c = client
    r = c.post("/api/v1/items", json={"item_code": "BOLT-M8", "name": "볼트 M8"})
    assert r.status_code == 201 and r.json()["item_code"] == "BOLT-M8"
    created = datetime.fromisoformat(r.json()["created_at"])   # 기존 REST 처럼 ISO 8601 UTC
    assert created.utcoffset() == timedelta(0) and abs(created.timestamp() - time.time()) < 60
    assert c.post("/api/v1/items", json={"item_code": "BOLT-M8", "name": "x"}).status_code == 409
    assert c.post("/api/v1/items", json={"item_code": "", "name": "x"}).status_code == 422

    bad = c.post("/api/v1/sites/hq/containers", json={"containers": [
        {"container_id": "BOX-1", "item_code": "BOLT-M8", "qty": 5, "location": "S1"},
        {"container_id": "BOX-2", "item_code": "BOLT-M8", "qty": 5, "location": "ST-1"},
    ]})
    assert bad.status_code == 422
    assert [e["row"] for e in bad.json()["detail"]["errors"]] == [2]
    assert c.get("/api/v1/sites/hq/containers").json()["total"] == 0

    ok = c.post("/api/v1/sites/hq/containers", json={"containers": [
        {"container_id": "BOX-1", "item_code": "BOLT-M8", "qty": 5, "location": "S1"},
        {"container_id": "BOX-2", "location": "S2"},
    ]})
    assert ok.status_code == 201 and ok.json() == {"count": 2}
    page = c.get("/api/v1/sites/hq/containers", params={"status": "STORED"}).json()
    assert page["total"] == 1 and page["items"][0]["container_id"] == "BOX-1"
    first = page["items"][0]
    assert datetime.fromisoformat(first["updated_at"]).utcoffset() == timedelta(0)
    assert first["created_at"] == first["updated_at"]
    stock = c.get("/api/v1/items", params={"with_stock": "true", "site_id": "hq"}).json()["items"]
    assert stock[0]["stored"] == 5

    assert c.get("/api/v1/sites/nope/containers").status_code == 404
    assert c.get("/api/v1/items", params={"with_stock": "true", "site_id": "nope"}).status_code == 404
    for qty in (True, "3", 1.0):   # 정수로 바꿔 받지 않는다
        r = c.post("/api/v1/sites/hq/containers", json={"containers": [
            {"container_id": "BOX-Q", "item_code": "BOLT-M8", "qty": qty, "location": "S3"}]})
        assert r.status_code == 422 and r.json()["detail"][0]["loc"][-1] == "qty", (qty, r.text)
    assert c.post("/api/v1/sites/nope/containers", json={"containers": []}).status_code == 404
    assert c.post("/api/v1/sites/hq/containers", json={"containers": []}).status_code == 422
    assert c.get("/api/v1/sites/hq/containers", params={"size": 0}).status_code == 422


def test_legacy_data_without_storage(client):
    """storage 종류가 생기기 전의 맵·목적지 데이터를 그대로 읽는다 (#50 팀장 요청)."""
    c, sites = client, app.state.sites
    # 픽스처가 올린 VENDOR 맵은 storage 이전 형식이다 (location_meta.json 에 station 만 있다)
    ann = sites.map_store("hq").load_annotations("floor-1")
    kinds = {loc.type for loc in ann.locations}
    assert kinds and LocationType.STORAGE not in kinds

    # storage 이전에 저장된 locations.json 항목(옛 종류)도 그대로 읽힌다
    path = sites.location_store("hq")._path
    raw = json.loads(path.read_text(encoding="utf-8"))
    raw["locations"]["OLD-1"] = {"map_id": "floor-1", "x": 2.0, "y": 2.0, "theta": 0.0, "type": "parking"}
    path.write_text(json.dumps(raw, ensure_ascii=False), encoding="utf-8")
    r = c.get("/api/v1/sites/hq/locations")
    assert r.status_code == 200, r.text
    got = {loc["name"]: loc["type"] for loc in r.json()}
    assert got["OLD-1"] == "parking" and got["S1"] == "storage" and got["ST-1"] == "station"

    # 옛 종류의 위치에는 컨테이너를 두지 못한다 (보관 슬롯만 허용)
    c.post("/api/v1/items", json={"item_code": "BOLT-M8", "name": "볼트 M8"})
    bad = c.post("/api/v1/sites/hq/containers", json={"containers": [
        {"container_id": "BOX-9", "item_code": "BOLT-M8", "qty": 1, "location": "OLD-1"}]})
    assert bad.status_code == 422

    # 모르는 종류는 other 로 읽는다 (storage 를 모르는 옛 사본이 새 데이터를 읽는 경우와 같은 규칙)
    assert LocationType("future-kind") is LocationType.OTHER
