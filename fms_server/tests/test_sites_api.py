"""Site / Map / Robot REST API 테스트."""

from __future__ import annotations

import io
import json
import uuid
import zipfile
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from common.schemas import ConnectionState, RobotState
from fms_server.main import app
from fms_server.sites import SiteRegistry
from fms_server.tests.factories import make_state, upload_map

VENDOR = Path("maps/641931de9eae7cecb34d5765")


@pytest.fixture
def client(tmp_path):
    with TestClient(app) as c:
        registry = SiteRegistry(tmp_path)
        app.state.sites = registry
        # 코디네이터/브로드캐스터는 lifespan 에서 registry 를 캡처했으므로 같이 갈아끼운다
        app.state.coordinator._registry = registry
        app.state.broadcaster._registry = registry
        yield c


def _files():
    return [
        ("files", (p.name, p.read_bytes(), "application/octet-stream"))
        for p in VENDOR.iterdir()
        if p.is_file()
    ]


def _make_site_with_map(client, site_id="hq", map_id="floor-1", activate=True):
    client.post("/api/v1/sites", json={"site_id": site_id, "name": "본사"})
    r = upload_map(client, f"/api/v1/sites/{site_id}/maps", {"map_id": map_id, "activate": str(activate).lower()}, _files())
    assert r.status_code == 200, r.text
    return r.json()


# =============================================================================
# Site
# =============================================================================

def test_create_and_get_site(client):
    r = client.post("/api/v1/sites", json={"site_id": "hq", "name": "본사"})
    assert r.status_code == 200
    assert r.json()["site_id"] == "hq"

    dup = client.post("/api/v1/sites", json={"site_id": "hq", "name": "x"})
    assert dup.status_code == 409

    detail = client.get("/api/v1/sites/hq").json()
    assert detail["name"] == "본사"
    assert detail["maps"] == []
    assert detail["robots"] == []


def test_get_unknown_site_404(client):
    assert client.get("/api/v1/sites/nope").status_code == 404


# =============================================================================
# Map
# =============================================================================

def test_upload_map_to_site(client):
    body = _make_site_with_map(client)
    assert body["site_id"] == "hq"
    assert body["map_id"] == "floor-1"
    assert body["created"] is True
    assert any("prohibit zone" in w for w in body["warnings"])

    maps = client.get("/api/v1/sites/hq/maps").json()
    assert maps[0]["map_id"] == "floor-1"
    assert maps[0]["active_version"] == body["version"]


def test_upload_to_missing_site_404(client):
    r = upload_map(client, "/api/v1/sites/ghost/maps", {"map_id": "floor-1"}, _files())
    assert r.status_code == 404


def test_bundle_and_manifest(client):
    body = _make_site_with_map(client)
    version = body["version"]

    manifest = client.get("/api/v1/sites/hq/maps/floor-1/manifest").json()
    assert manifest["version"] == version

    bundle = client.get("/api/v1/sites/hq/maps/floor-1/bundle")
    assert bundle.status_code == 200
    assert bundle.headers["x-map-version"] == version
    zf = zipfile.ZipFile(io.BytesIO(bundle.content))
    assert set(zf.namelist()) == {
        "fms_map.json", "navi_gridmap.baked.png", "annotations.json", "manifest.json"
    }


def test_two_maps_per_site(client):
    client.post("/api/v1/sites", json={"site_id": "hq", "name": "본사"})
    for mid, dsp in (("floor-1", "0"), ("floor-2", "2")):
        r = upload_map(client, f"/api/v1/sites/hq/maps", {"map_id": mid, "despeckle_iterations": dsp, "activate": "true"}, _files())
        assert r.status_code == 200
    maps = {m["map_id"] for m in client.get("/api/v1/sites/hq/maps").json()}
    assert maps == {"floor-1", "floor-2"}


# =============================================================================
# Robot 등록 + SET_MAP 타겟팅
# =============================================================================

def test_register_robot_and_becomes_available(client):
    body = _make_site_with_map(client)
    version = body["version"]

    fleet = app.state.fleet
    # 로봇이 배정 맵의 활성 버전을 이미 들고 접속했다고 치자
    fleet.apply_state(make_state("AMR-001", RobotState.IDLE, map_id="floor-1", map_version=version))
    fleet.apply_connection("AMR-001", ConnectionState.ONLINE)
    try:
        # 등록 전: UNREGISTERED
        v = client.get("/api/v1/robots/AMR-001").json()
        assert v["liveness"] == "UNREGISTERED" and v["available_for_job"] is False

        # 등록
        reg = client.post(
            "/api/v1/sites/hq/robots", json={"robot_id": "AMR-001", "map_id": "floor-1"}
        )
        assert reg.status_code == 200
        assert reg.json()["assignment"]["map_id"] == "floor-1"

        # 등록 후: ONLINE + map_synced + available
        v = client.get("/api/v1/robots/AMR-001").json()
        assert v["registered"] is True
        assert v["liveness"] == "ONLINE"
        assert v["map_synced"] is True
        assert v["available_for_job"] is True
        assert v["site_id"] == "hq"
    finally:
        fleet.forget("AMR-001")


def test_move_robot_between_sites(client):
    _make_site_with_map(client)
    _make_site_with_map(client, site_id="branch")
    source = "/api/v1/sites/hq/robots"
    target = "/api/v1/sites/branch/robots"
    robot = {"robot_id": "AMR-MOVE", "map_id": "floor-1"}
    assert client.post(source, json=robot).status_code == 200
    move = {**robot, "from_site_id": "hq"}
    assert client.post(target, json={**move, "map_id": "missing"}).status_code == 422
    assert len(client.get(source).json()) == 1
    assert client.post(target, json=move).status_code == 200
    assert client.get(source).json() == []
    assert client.get(target).json()[0]["robot_id"] == robot["robot_id"]


def test_set_map_carries_map_id(client, monkeypatch):
    """SET_MAP 의 map_id params 는 맵 id 그대로다."""

    sent = []
    monkeypatch.setattr(app.state.mqtt, "publish_instant", lambda a: sent.append(a))

    body = _make_site_with_map(client)  # hq / floor-1
    fleet = app.state.fleet
    fleet.apply_state(make_state("AMR-U", RobotState.IDLE))
    fleet.apply_connection("AMR-U", ConnectionState.ONLINE)
    try:
        client.post("/api/v1/sites/hq/robots", json={"robot_id": "AMR-U", "map_id": "floor-1"})
        assert sent, "SET_MAP 이 발행되지 않았다"
        params = sent[-1].params
        uid = "floor-1"
        assert params["map_id"] == uid
        assert params["map_version"] == body["version"]
        assert "/sites/hq/maps/floor-1/bundle" in params["url"]  
    finally:
        fleet.forget("AMR-U")


def test_map_uid_in_responses(client):

    body = _make_site_with_map(client)
    uid = "floor-1"
    assert body["map_uid"] == uid

    m = client.get("/api/v1/sites/hq/maps/floor-1").json()
    assert m["map_uid"] == uid

    bundle = client.get("/api/v1/sites/hq/maps/floor-1/bundle")
    zf = zipfile.ZipFile(io.BytesIO(bundle.content))
    import json as _json
    fms_map = _json.loads(zf.read("fms_map.json"))
    assert fms_map["name"] == uid


def test_register_robot_unknown_map_422(client):
    client.post("/api/v1/sites", json={"site_id": "hq", "name": "본사"})
    r = client.post(
        "/api/v1/sites/hq/robots", json={"robot_id": "AMR-001", "map_id": "ghost"}
    )
    assert r.status_code == 422


def test_robot_with_stale_map_not_available(client):
    body = _make_site_with_map(client)

    fleet = app.state.fleet
    # 로봇이 옛 버전을 들고 있음
    fleet.apply_state(make_state("AMR-002", RobotState.IDLE, map_id="floor-1", map_version="old000000000"))
    fleet.apply_connection("AMR-002", ConnectionState.ONLINE)
    try:
        client.post(
            "/api/v1/sites/hq/robots", json={"robot_id": "AMR-002", "map_id": "floor-1"}
        )
        v = client.get("/api/v1/robots/AMR-002").json()
        assert v["registered"] is True
        assert v["map_synced"] is False
        assert v["available_for_job"] is False  # 맵 버전 불일치
    finally:
        fleet.forget("AMR-002")


def test_reassign_and_unregister(client):
    client.post("/api/v1/sites", json={"site_id": "hq", "name": "본사"})
    for mid, dsp in (("floor-1", "0"), ("floor-2", "2")):
        upload_map(client, "/api/v1/sites/hq/maps", {"map_id": mid, "despeckle_iterations": dsp, "activate": "true"}, _files())
    client.post("/api/v1/sites/hq/robots", json={"robot_id": "AMR-003", "map_id": "floor-1"})

    put = client.put("/api/v1/sites/hq/robots/AMR-003", json={"map_id": "floor-2"})
    assert put.status_code == 200
    assert put.json()["assignment"]["map_id"] == "floor-2"

    dele = client.delete("/api/v1/sites/hq/robots/AMR-003")
    assert dele.status_code == 200
    assert client.get("/api/v1/sites/hq/robots").json() == []


def test_delete_site_with_robots_conflict(client):
    _make_site_with_map(client)
    client.post("/api/v1/sites/hq/robots", json={"robot_id": "AMR-9", "map_id": "floor-1"})
    assert client.delete("/api/v1/sites/hq").status_code == 409
    assert client.delete("/api/v1/sites/hq?force=true").status_code == 200


def test_upload_generated_map_without_grid_cfg(client):
    import json

    client.post('/api/v1/sites', json={'site_id': 'generated', 'name': '생성 맵 현장'})
    source = Path('maps/gen_loop')
    metadata = json.loads((source / 'fms_map.json').read_text())
    files = [("files", (name, (source / name).read_bytes()))
             for name in ('fms_map.json', metadata['image'])]
    response = upload_map(client, '/api/v1/sites/generated/maps', {'map_id': 'loop', 'activate': 'true'}, files)
    assert response.status_code == 200, response.text
    result = response.json()
    base = '/api/v1/sites/generated/maps/loop'
    meta = client.get(f'{base}/files/fms_map.json').json()
    assert meta['resolution'] == metadata['resolution']
    assert meta['origin_x'] == metadata['origin_x']
    assert meta['origin_y'] == metadata['origin_y']
    assert meta['name'] == result['map_uid']
    assert client.get(f'{base}/files/{meta["image"]}').status_code == 200
    assert client.get(f'{base}/files/annotations.json').json()['zones'] == []
    assert client.get(f'{base}/bundle').status_code == 200

    # 깨진 메타데이터는 서버 오류(500)가 아니라 업로드 오류(422)다.
    files = [('files', ('fms_map.json', b'{broken'))]
    response = upload_map(client, '/api/v1/sites/generated/maps', {'map_id': 'bad'}, files)
    assert response.status_code == 422


# =============================================================================
# 맵 UUID / 이름 / 내려받기
# =============================================================================

MAPS = "/api/v1/sites/hq/maps"


def _upload(client, files=None, **data):
    return client.post(MAPS, data={"activate": "true", **data}, files=files or _files())


def test_upload_issues_uuid_and_new_version_for_existing(client):
    client.post("/api/v1/sites", json={"site_id": "hq", "name": "본사"})
    first = _upload(client, name="1층").json()
    map_id = first["map_id"]
    assert str(uuid.UUID(map_id)) == map_id == first["map_uid"]
    assert first["name"] == "1층"
    assert (app.state.sites.map_store("hq").root / map_id / "map.json").is_file()

    again = _upload(client, map_id=map_id, despeckle_iterations="2").json()
    assert again["map_id"] == map_id and again["name"] == "1층"
    assert again["version"] != first["version"]
    assert len(client.get(MAPS).json()) == 1

    other = _upload(client).json()
    assert other["map_id"] != map_id


def test_upload_unknown_id_404_and_duplicate_name_409(client):
    client.post("/api/v1/sites", json={"site_id": "hq", "name": "본사"})
    assert _upload(client, map_id=str(uuid.uuid4())).status_code == 404
    assert _upload(client, name="1층").status_code == 200
    assert _upload(client, name="1층").status_code == 409
    assert len(client.get(MAPS).json()) == 1


def test_export_zip_roundtrip(client):
    client.post("/api/v1/sites", json={"site_id": "hq", "name": "본사"})
    files = _files() + [("files", ("chargers.json", b'{"chargers":[{"id":"c1","x":1.0,"y":2.0,"theta":0.0}]}'))]
    first = _upload(client, files, name="1층", despeckle_iterations="1").json()
    map_id = first["map_id"]
    client.post("/api/v1/sites/hq/locations",
                json={"name": "dest", "map_id": map_id, "x": 3.0, "y": 4.0, "theta": 1.0})

    r = client.get(f"{MAPS}/{map_id}/export")
    assert r.status_code == 200
    assert "filename*=UTF-8''1%EC%B8%B5-" in r.headers["content-disposition"]
    zf = zipfile.ZipFile(io.BytesIO(r.content))
    names = set(zf.namelist())
    assert {f"{map_id}/{n}" for n in ("fms_map.json", "map.json", "fms_locations.json", "chargers.json",
                                      "bundle/manifest.json")} <= names
    meta = json.loads(zf.read(f"{map_id}/fms_map.json"))
    assert meta["name"] == map_id
    assert f"{map_id}/{meta['image']}" in names

    # 다른 현장에 올리면 새 UUID, 내용(구역·충전기·목적지·이름)은 같다
    client.post("/api/v1/sites", json={"site_id": "branch", "name": "지점"})
    up = client.post("/api/v1/sites/branch/maps", data={"activate": "true"},
                     files=[("files", ("map.zip", r.content))])
    assert up.status_code == 200, up.text
    copy = up.json()
    assert copy["map_id"] != map_id and copy["name"] == "1층"
    registry = app.state.sites
    src, dst = registry.map_store("hq"), registry.map_store("branch")
    a, b = src.load_annotations(map_id), dst.load_annotations(copy["map_id"])
    assert a.zones == b.zones and a.locations == b.locations
    assert dst.file_path(copy["map_id"], "chargers.json").read_bytes() == \
        src.file_path(map_id, "chargers.json").read_bytes()
    assert dst.manifest(copy["map_id"])["despeckle_iterations"] == 1
    loc = client.get("/api/v1/sites/branch/locations/dest").json()
    assert (loc["map_id"], loc["x"], loc["theta"]) == (copy["map_id"], 3.0, 1.0)

    # 같은 현장에 새 맵으로 올리면 이름은 번호가 붙고, 이미 있는 목적지는 건드리지 않는다
    dup = client.post(MAPS, data={"activate": "true"}, files=[("files", ("map.zip", r.content))]).json()
    assert dup["name"] == "1층 (2)"
    assert any("dest" in w for w in dup["warnings"])
    assert client.get("/api/v1/sites/hq/locations/dest").json()["map_id"] == map_id


def test_upload_broken_zip_422(client):
    client.post("/api/v1/sites", json={"site_id": "hq", "name": "본사"})
    assert _upload(client, [("files", ("map.zip", b"nope"))]).status_code == 422
