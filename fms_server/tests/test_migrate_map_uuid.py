"""옛 map_id 폴더를 UUID 맵으로 바꾸는 `tools/migrate_map_uuid.py` 테스트."""

from __future__ import annotations

import json
import uuid
from pathlib import Path

from fms_server.mapkit.store import MapStore
from tools.migrate_map_uuid import migrate, old_uid

VENDOR = Path("maps/641931de9eae7cecb34d5765")


def test_migrate_renames_map_and_references(tmp_path):
    root = tmp_path / "data"
    site = root / "sites" / "hq"
    store = MapStore(site / "maps", site_id="hq")
    version = store.ingest_upload(
        "floor-1", {p.name: p.read_bytes() for p in VENDOR.iterdir() if p.is_file()},
        activate=True).version
    (store.root / "floor-1" / "map.json").unlink()      # 옛 데이터에는 없다
    uid = old_uid("hq", "floor-1")
    files = {
        site / "site.json": {"robots": {"AMR-1": {"map_id": "floor-1"}}, "ops": {"map_ids": ["floor-1"]}},
        site / "jobs.json": {"jobs": {"J1": {"name": "floor-1", "traffic": {"map": "hq/floor-1", "uid": uid},
                                            "stages": [{"from_map": "floor-1", "to_map": "floor-10"}]}}},
        root / "traffic.json": {"limits": {"hq/floor-1": 2, "hq/floor-10": 1},
                                "leases": {"zone:hq/floor-1:z1": {"map": "hq/floor-1"}}},
    }
    for path, data in files.items():
        path.write_text(json.dumps(data))

    assert migrate(root, dry_run=True, log=lambda _: None)
    assert (store.root / "floor-1").is_dir()
    new = migrate(root, log=lambda _: None)[("hq", "floor-1")]

    assert str(uuid.UUID(new)) == new
    assert not (store.root / "floor-1").exists()
    assert store.map_name(new) == "floor-1" and store.active_version(new) == version
    assert store.load_map_model(new).metadata.name == new
    assert store.load_annotations(new).map_id == new
    assert store.manifest(new)["map_uid"] == new
    assert store.verify_integrity(new) == []

    read = lambda p: json.loads(p.read_text())
    assert read(site / "site.json") == {"robots": {"AMR-1": {"map_id": new}}, "ops": {"map_ids": [new]}}
    job = read(site / "jobs.json")["jobs"]["J1"]
    assert job["name"] == "floor-1"                     # 맵 참조가 아닌 값은 그대로
    assert job["traffic"] == {"map": f"hq/{new}", "uid": new}
    assert job["stages"] == [{"from_map": new, "to_map": "floor-10"}]
    traffic = read(root / "traffic.json")
    assert traffic["limits"] == {f"hq/{new}": 2, "hq/floor-10": 1}
    assert traffic["leases"] == {f"zone:hq/{new}:z1": {"map": f"hq/{new}"}}
    assert len(list(tmp_path.glob("data.backup-*"))) == 1

    # 다시 실행해도 아무것도 안 바뀐다
    assert migrate(root, log=lambda _: None) == {}
