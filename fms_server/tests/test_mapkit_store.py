"""맵 저장소 (store + bake) 단위 테스트. 실제 벤더 맵으로 돈다."""

from __future__ import annotations

import io
import json
import uuid
import zipfile
from pathlib import Path

import numpy as np
import pytest

from common.map_model import MapModel
from fms_server.mapkit.bake import _polygon_pixel_mask, despeckle_occupied
from fms_server.mapkit.store import MapNameConflict, MapStore, MapStoreError, new_map_id

VENDOR = Path("maps/641931de9eae7cecb34d5765")
MAP_ID = "floor-1"
SITE_ID = "hq"


def _vendor_files() -> dict[str, bytes]:
    return {p.name: p.read_bytes() for p in VENDOR.iterdir() if p.is_file()}


@pytest.fixture
def store(tmp_path) -> MapStore:
    return MapStore(tmp_path / "maps", site_id=SITE_ID)


# =============================================================================
# 맵 식별자
# =============================================================================

def test_new_map_id_is_uuid():
    a, b = new_map_id(), new_map_id()
    assert a != b
    assert str(uuid.UUID(a)) == a


def test_bundle_carries_map_id(store):
    r = store.ingest_upload(MAP_ID, _vendor_files(), activate=True, name="1층")
    assert r.map_uid == MAP_ID
    assert store.load_map_model(MAP_ID).metadata.name == MAP_ID     # fms_map.json name
    assert store.load_annotations(MAP_ID).map_id == MAP_ID          # annotations.json map_id

    manifest = store.manifest(MAP_ID)
    assert manifest["map_id"] == manifest["map_uid"] == MAP_ID
    assert manifest["site_id"] == SITE_ID
    assert manifest["name"] == store.get_map(MAP_ID).name == "1층"


def test_map_name_is_unique_and_kept(store):
    store.ingest_upload(MAP_ID, _vendor_files(), name="1층")
    with pytest.raises(MapNameConflict):
        store.ingest_upload("other", _vendor_files(), name="1층")
    store.ingest_upload(MAP_ID, _vendor_files())          # 이름 생략 = 유지
    assert store.map_name(MAP_ID) == "1층"
    store.ingest_upload(MAP_ID, _vendor_files(), name="2층")
    assert store.map_name(MAP_ID) == "2층"


def test_ingest_produces_bundle(store):
    r = store.ingest_upload(MAP_ID, _vendor_files(), activate=True)
    assert r.created is True
    assert len(r.version) == 12

    names = zipfile.ZipFile(io.BytesIO(store.bundle_zip(MAP_ID))).namelist()
    assert set(names) == {"fms_map.json", "navi_gridmap.baked.png", "annotations.json", "manifest.json"}


def test_ingest_is_idempotent(store):
    files = _vendor_files()
    a = store.ingest_upload(MAP_ID, files)
    b = store.ingest_upload(MAP_ID, files)
    assert a.version == b.version
    assert a.created is True and b.created is False


def test_despeckle_changes_version(store):
    files = _vendor_files()
    a = store.ingest_upload(MAP_ID, files, despeckle_iterations=0)
    b = store.ingest_upload(MAP_ID, files, despeckle_iterations=2)
    assert a.version != b.version


def test_missing_coordinate_metadata_rejected(store):
    files = _vendor_files()
    del files["grid_cfg.grid"]
    del files["fms_map.json"]
    with pytest.raises(MapStoreError):
        store.ingest_upload(MAP_ID, files)


def test_prohibit_zones_are_baked(store):
    """구운 grid 에서 prohibit zone 영역이 FREE 가 아니어야 한다."""
    r = store.ingest_upload(MAP_ID, _vendor_files(), activate=True)
    model = store.load_map_model(MAP_ID)
    site = store.load_annotations(MAP_ID)  # activate=True 라 활성 버전으로 해석됨
    codes = model.classify_grid()

    for zone in site.prohibit_zones():
        mask = _polygon_pixel_mask(model, [(p.x, p.y) for p in zone.polygon])
        free_inside = int((mask & (codes == 2)).sum())
        assert free_inside == 0, f"zone {zone.name}: 구운 뒤에도 FREE 픽셀 {free_inside}개 남음"

    assert r.stats["zone_baked_px"] > 0


def test_annotations_theta_normalized(store):
    r = store.ingest_upload(MAP_ID, _vendor_files())
    site = store.load_annotations(MAP_ID, r.version)
    loc = site.location_by_name("SCHAE38")
    assert loc is not None
    assert -3.15 <= loc.pose.theta <= 3.15


def test_integrity_check_passes(store):
    r = store.ingest_upload(MAP_ID, _vendor_files())
    assert store.verify_integrity(MAP_ID, r.version) == []


def test_integrity_detects_tamper(store):
    r = store.ingest_upload(MAP_ID, _vendor_files())
    baked = store._version_dir(MAP_ID, r.version) / "navi_gridmap.baked.png"
    baked.write_bytes(baked.read_bytes() + b"junk")
    problems = store.verify_integrity(MAP_ID, r.version)
    assert any("navi_gridmap.baked.png" in p for p in problems)


def test_integrity_ignores_crlf_vs_lf_in_json(store):
    """Windows 에서 만든 맵(manifest 해시가 CRLF 기준)을 git 이 LF 로 저장해 와도 정상으로 본다."""
    r = store.ingest_upload(MAP_ID, _vendor_files())
    vdir = store._version_dir(MAP_ID, r.version)
    meta = vdir / "fms_map.json"
    lf = meta.read_bytes().replace(b"\r\n", b"\n")
    manifest_path = vdir / "manifest.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    import hashlib
    manifest["files"]["fms_map.json"] = hashlib.sha256(lf.replace(b"\n", b"\r\n")).hexdigest()
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
    meta.write_bytes(lf)
    assert store.verify_integrity(MAP_ID, r.version) == []
    meta.write_bytes(lf + b" ")                    # 내용이 달라지면 여전히 잡는다
    assert any("fms_map.json" in p for p in store.verify_integrity(MAP_ID, r.version))


def test_activate_and_resolve(store):
    files = _vendor_files()
    r1 = store.ingest_upload(MAP_ID, files, despeckle_iterations=0)
    r2 = store.ingest_upload(MAP_ID, files, despeckle_iterations=2)

    assert store.active_version(MAP_ID) is None
    with pytest.raises(MapStoreError):
        store.resolve_version(MAP_ID, None)

    store.activate(MAP_ID, r2.version)
    assert store.active_version(MAP_ID) == r2.version
    assert store.resolve_version(MAP_ID, None) == r2.version
    assert store.resolve_version(MAP_ID, r1.version) == r1.version


def test_activate_unknown_version_rejected(store):
    store.ingest_upload(MAP_ID, _vendor_files())
    with pytest.raises(MapStoreError):
        store.activate(MAP_ID, "deadbeefcafe")


def test_path_traversal_blocked(store):
    with pytest.raises(MapStoreError):
        store._map_dir("../etc")
    with pytest.raises(MapStoreError):
        store.file_path(MAP_ID, "../../../etc/passwd", version="x")


def test_despeckle_only_reclassifies_occupied():
    codes = np.full((5, 5), 2, dtype=np.uint8)
    codes[2, 2] = 0  # 고립 OCCUPIED 한 점
    out, removed = despeckle_occupied(codes, iterations=1)
    assert removed == 1
    assert out[2, 2] == 1  # OCCUPIED -> UNKNOWN (FREE 아님)
    assert (out == 2).sum() == 24


# 생성 맵은 fms_map.json과 그 이미지 두 파일만으로 업로드할 수 있다.
def _generated_files():
    source = Path('maps/gen_loop')
    metadata = json.loads((source / 'fms_map.json').read_text())
    # 기본값과 다른 임계값도 FMS에서 유실되지 않아야 한다.
    metadata.update(occupied_thresh=50, free_thresh=210)
    return {
        'fms_map.json': json.dumps(metadata).encode(),
        metadata['image']: (source / metadata['image']).read_bytes(),
    }


def test_generated_map_bundle_without_vendor_files(store):
    files = _generated_files()
    source = json.loads(files['fms_map.json'])
    result = store.ingest_upload('generated', files, activate=True)
    model = store.load_map_model('generated')
    for key in ('resolution', 'origin_x', 'origin_y', 'width_px', 'height_px',
                'occupied_thresh', 'free_thresh'):
        assert getattr(model.metadata, key) == source[key]
    assert model.metadata.name == result.map_uid
    assert model.metadata.image == 'navi_gridmap.baked.png'
    assert model.classify_grid().shape == (source['height_px'], source['width_px'])
    annotations = store.load_annotations('generated')
    assert annotations.locations == []
    assert annotations.zones == []
    assert store.verify_integrity('generated', result.version) == []
    assert set(zipfile.ZipFile(io.BytesIO(store.bundle_zip('generated'))).namelist()) == {
        'fms_map.json', 'navi_gridmap.baked.png', 'annotations.json', 'manifest.json',
    }
    again = store.ingest_upload('generated', files)
    assert again.version == result.version
    assert again.created is False


@pytest.mark.parametrize('bad', [
    {'resolution': 0}, {'origin_x': float('nan')}, {'resolution': float('inf')},
    {'width_px': 1}, {'occupied_thresh': 220}, {'image': '../outside.png'},
    {'image': 'missing.png'},
])
def test_invalid_generated_map_rejected(store, bad):
    files = _generated_files()
    metadata = json.loads(files['fms_map.json'])
    metadata.update(bad)
    files['fms_map.json'] = json.dumps(metadata).encode()
    with pytest.raises(MapStoreError):
        store.ingest_upload('invalid', files)
    assert store.list_maps() == []


def test_vendor_cfg_still_takes_priority(store):
    files = _vendor_files()
    original = store.ingest_upload('vendor', files)
    files['fms_map.json'] = b'not valid JSON'
    result = store.ingest_upload('vendor', files)
    assert result.version == original.version


# =============================================================================
# 오래된 버전 정리
# =============================================================================

def test_old_versions_are_pruned_but_active_is_kept(store):
    first = store.ingest_upload(MAP_ID, _vendor_files(), activate=True, name="1층").version
    versions = [first]
    for n in range(1, 8):
        r = store.ingest_upload(MAP_ID, _vendor_files(), despeckle_iterations=n)
        if r.version not in versions:
            versions.append(r.version)
    assert len(versions) >= 7, "despeckle 설정마다 다른 버전이 나와야 시험이 된다"
    left = [v.version for v in store.get_map(MAP_ID).versions]
    assert len(left) == 6                                   # 최근 5개 + 활성(가장 오래된 첫 버전)
    assert first in left and store.active_version(MAP_ID) == first
    assert left[-5:] == versions[-5:]
    assert not set(versions[1:-5]) & set(left)              # 중간의 오래된 버전은 삭제


def test_prune_keeps_everything_when_disabled(store):
    store.ingest_upload(MAP_ID, _vendor_files(), activate=True)
    for n in range(1, 7):
        store.ingest_upload(MAP_ID, _vendor_files(), despeckle_iterations=n)
    before = len(store.get_map(MAP_ID).versions)
    assert store.prune_versions(MAP_ID, keep=0) == []
    assert len(store.get_map(MAP_ID).versions) == before
