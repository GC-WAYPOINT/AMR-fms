"""
맵 저장소
=========

벤더 맵 폴더를 업로드받아 인제스트(정규화 + 굽기)한 뒤 버전을 매겨 보관한다.
로봇은 여기서 **구워진 번들**만 HTTP 로 받아 간다.

디스크 레이아웃
--------------
    {site}/maps/{map_id}/         map_id = FMS 가 발급한 UUID
      map.json                    {"name": 표시 이름}  (site 안에서 유일)
      {version}/
        fms_map.json              image -> navi_gridmap.baked.png 를 가리킨다
        navi_gridmap.baked.png    despeckle + prohibit zone 구운 grid (로봇이 쓰는 것)
        annotations.json                 정규화된 MapAnnotations (location/zone)
        manifest.json             {map_id, version, files:{name:sha256}, ...}
        source/                   벤더 원본 파일 그대로 (재굽기용, 번들엔 미포함)
      active                      활성 버전 문자열 한 줄

맵 식별자
---------
새 맵은 FMS 가 `new_map_id()` 로 UUID 를 발급한다. 그 값이 저장 폴더명, API 의 `map_id`,
로봇이 보는 이름(`map_uid`: `fms_map.json` name, `annotations.json` map_id, SET_MAP, State.map_id)에
모두 같게 쓰인다. 사람이 읽는 이름은 `map.json` 에만 있다.

버전
----
`fms_map.json` + `navi_gridmap.baked.png` + `annotations.json` 의 sha256 을 정렬·결합해
다시 해시한 것의 앞 12자. 같은 입력 + 같은 despeckle 설정이면 같은 버전이 나온다
(멱등). manifest.json 은 자기 자신을 해시에 넣지 않는다.
"""

from __future__ import annotations

import hashlib
import io
import json
import unicodedata
import logging
import os
import shutil
import tempfile
import threading
import uuid
import zipfile
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

from common.map_model import MapMetadata, MapModel
from fms_server.mapkit import ingest
from fms_server.mapkit.bake import bake, save_baked_png

log = logging.getLogger("fms.mapkit.store")

BAKED_IMAGE_NAME = "navi_gridmap.baked.png"
FMS_MAP_NAME = "fms_map.json"
ANNOTATIONS_NAME = "annotations.json"
MANIFEST_NAME = "manifest.json"
ACTIVE_NAME = "active"
SOURCE_DIR = "source"
MAP_INFO_NAME = "map.json"
LOCATIONS_EXPORT_NAME = "fms_locations.json"
BUNDLE_DIR = "bundle"          # export zip 안의 로봇용 번들 폴더 (재업로드 때 무시)
MAX_ZIP_BYTES = 200 * 1024 * 1024
# 맵마다 보관할 최근 버전 수 (활성 버전은 이 수와 별개로 항상 남긴다). 편집 때마다 버전이 하나씩 늘어
# cleanroom2 는 400개·640MB 까지 쌓였다. 0 이하면 지우지 않는다.
KEEP_VERSIONS = int(os.environ.get("FMS_MAP_KEEP_VERSIONS", "5") or 0)

# SiteRegistry는 요청마다 MapStore를 만들므로 편집/활성화 락은 인스턴스 간 공유한다.
_EDIT_LOCK = threading.RLock()

# 로봇 번들에 들어가는 파일 (source/ 는 제외)
BUNDLE_FILES = (FMS_MAP_NAME, BAKED_IMAGE_NAME, ANNOTATIONS_NAME, MANIFEST_NAME, "chargers.json")

# 버전 해시 계산에 쓰는 파일 (manifest 제외 — 닭과 달걀)
_HASHED_FILES = (FMS_MAP_NAME, BAKED_IMAGE_NAME, ANNOTATIONS_NAME)


class MapStoreError(Exception):
    pass


class MapVersionConflict(MapStoreError):
    pass


class MapNameConflict(MapStoreError):
    pass


class ZoneNotFound(MapStoreError):
    pass


@dataclass
class IngestResult:
    map_id: str             # FMS 가 발급한 UUID
    map_uid: str            # 로봇이 보는 이름 (= map_id)
    name: str               # 표시 이름
    version: str
    created: bool           # False = 같은 버전이 이미 있었음 (멱등)
    warnings: list[str]
    stats: dict


@dataclass
class VersionInfo:
    version: str
    created_at: str
    is_active: bool


@dataclass
class MapSummary:
    map_id: str
    map_uid: str
    name: str
    active_version: Optional[str]
    versions: list[VersionInfo]


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def new_map_id() -> str:
    return str(uuid.uuid4())


class MapStore:
    def __init__(self, root: Path, site_id: str = "") -> None:
        # 첫 쓰기 전까지 디렉터리를 만들지 않는다 (서버 기동/테스트에서 빈 폴더가
        # 생기는 걸 피한다). 읽기 경로는 없는 폴더를 그냥 "맵 없음" 으로 다룬다.
        self.root = Path(root)
        self.site_id = site_id

    def map_uid(self, map_id: str) -> str:
        """로봇이 보는 맵 이름. map_id 가 이미 전역 고유(UUID)라 그대로 쓴다."""
        return map_id

    def map_name(self, map_id: str) -> str:
        """표시 이름. `map.json` 이 없으면(변환 전 맵) map_id."""
        info = _read_json(self._map_dir(map_id) / MAP_INFO_NAME) or {}
        return info.get("name") or map_id

    def _free_name(self, base: str, map_id: str) -> str:
        """자동으로 정하는 이름: 이미 있으면 `이름 (2)`, `(3)` ... 으로 비켜 간다."""
        base = base.strip()[:120] or map_id
        taken = {m.name for m in self.list_maps() if m.map_id != map_id}
        name, n = base, 2
        while name in taken:
            name, n = f"{base} ({n})", n + 1
        return name

    def _check_name_free(self, name: str, map_id: str) -> None:
        if not name.strip() or len(name) > 128:
            raise MapStoreError("맵 이름은 1~128자여야 한다")
        for m in self.list_maps():
            if m.map_id != map_id and unicodedata.normalize("NFC", m.name) == unicodedata.normalize("NFC", name):
                raise MapNameConflict(f"같은 이름의 맵이 이미 있다: {name!r} ({m.map_id})")

    # -- 경로 헬퍼 ------------------------------------------------------

    def _map_dir(self, map_id: str) -> Path:
        _check_id(map_id)
        return self.root / map_id

    def _version_dir(self, map_id: str, version: str) -> Path:
        _check_id(version)
        return self._map_dir(map_id) / version

    # -- 인제스트 ------------------------------------------------------

    def ingest_upload(
        self,
        map_id: str,
        files: dict[str, bytes],
        *,
        despeckle_iterations: int = 0,
        activate: bool = False,
        name: Optional[str] = None,
        default_name: Optional[str] = None,
    ) -> IngestResult:
        """
        맵 파일 묶음을 받아 인제스트한다. `files`는 {파일명: 내용}이다.
        벤더 grid_cfg.grid 또는 생성 맵 fms_map.json과 참조 이미지가 필요하다.
        `name` 은 표시 이름이고 이미 쓰는 이름이면 거절한다. 없으면 기존 이름을 유지하고,
        새 맵이면 `default_name`(없으면 맵 메타의 이름)을 쓰되 겹치면 번호를 붙인다.
        """
        _check_id(map_id)
        # 한글 이름은 NFC 로 저장·비교한다. macOS 파일명 등에서 온 NFD 「1층」이 다른 이름으로 들어가지 않게 (QA D-21)
        name = unicodedata.normalize("NFC", name) if name is not None else None
        default_name = unicodedata.normalize("NFC", default_name) if default_name is not None else None
        if not {"grid_cfg.grid", FMS_MAP_NAME}.intersection(files):
            raise MapStoreError("grid_cfg.grid 또는 fms_map.json이 필요하다")

        with tempfile.TemporaryDirectory(prefix="fms-map-ingest-") as tmp:
            vendor_dir = Path(tmp) / "vendor"
            vendor_dir.mkdir()
            for filename, data in files.items():
                safe = _safe_filename(filename)
                (vendor_dir / safe).write_bytes(data)

            try:
                metadata, meta_warnings = ingest.build_metadata(vendor_dir)
                problems = ingest.verify(vendor_dir, metadata)
            except (ValueError, OSError) as exc:
                raise MapStoreError(f"맵 입력 오류: {exc}") from exc
            # verify 문제는 치명적이지 않다 (경고로 올린다). 좌표계가 명백히 깨진
            # 경우는 build_metadata 가 이미 예외를 던졌다.

            uid = self.map_uid(map_id)  # 로봇이 보는 맵 이름 (전역 고유)
            info_path = self._map_dir(map_id) / MAP_INFO_NAME
            current = (_read_json(info_path) or {}).get("name")
            if name is not None:
                self._check_name_free(name, map_id)
            display_name = name or current or self._free_name(default_name or metadata.name, map_id)

            # bake 에 map_id 자리로 uid 를 넘긴다 → annotations.json 의 map_id 가 uid 가 된다.
            # 임시로 version="pending", 해시 확정 후 다시 쓴다.
            result = bake(
                vendor_dir, metadata, uid, "pending",
                despeckle_iterations=despeckle_iterations,
            )

            staging = Path(tmp) / "staging"
            staging.mkdir()
            (staging / SOURCE_DIR).mkdir()
            for filename, data in files.items():
                if filename == FMS_MAP_NAME:
                    data = _rename_map_meta(data, uid)  # 원본 안의 식별자도 UUID 로
                (staging / SOURCE_DIR / _safe_filename(filename)).write_bytes(data)

            if "chargers.json" in files:
                from fms_server.mapkit.chargers import read_chargers
                try:
                    read_chargers(json.loads(files["chargers.json"]))
                except ValueError as exc:
                    raise MapStoreError(f"충전기 입력 오류: {exc}") from exc
                (staging / "chargers.json").write_bytes(files["chargers.json"])
            save_baked_png(result.baked_grey, staging / BAKED_IMAGE_NAME)

            # fms_map.json 의 name = uid. 로봇이 MapModel.metadata.name 으로 맵을 판별한다.
            baked_meta = metadata.model_copy(update={"image": BAKED_IMAGE_NAME, "name": uid})
            (staging / FMS_MAP_NAME).write_text(
                baked_meta.model_dump_json(indent=2) + "\n", encoding="utf-8"
            )

            # annotations.json — 버전 확정 전이라 일단 "pending" 으로 직렬화하고,
            # 해시는 map_version 필드를 뺀 상태로 계산해서 순환을 피한다.
            ann_wo_version = result.annotations.model_dump()
            ann_wo_version["map_version"] = ""
            ann_hash_input = json.dumps(ann_wo_version, sort_keys=True).encode("utf-8")

            file_hashes = {
                FMS_MAP_NAME: _sha256_file(staging / FMS_MAP_NAME),
                BAKED_IMAGE_NAME: _sha256_file(staging / BAKED_IMAGE_NAME),
                ANNOTATIONS_NAME: _sha256_bytes(ann_hash_input),
            }
            if "chargers.json" in files:
                file_hashes["chargers.json"] = _sha256_file(staging / "chargers.json")
            version = _compute_version(file_hashes)

            # 이제 진짜 버전으로 annotations.json 확정
            final_ann = result.annotations.model_copy(update={"map_version": version})
            (staging / ANNOTATIONS_NAME).write_text(
                final_ann.model_dump_json(indent=2) + "\n", encoding="utf-8"
            )

            all_warnings = list(meta_warnings) + [f"verify: {p}" for p in problems] + result.warnings

            manifest = {
                "map_uid": uid,
                "map_id": map_id,
                "site_id": self.site_id,
                "name": display_name,
                "version": version,
                "created_at": datetime.now(timezone.utc).isoformat(),
                "source_name": metadata.name,
                "despeckle_iterations": despeckle_iterations,
                "resolution": metadata.resolution,
                "origin": [metadata.origin_x, metadata.origin_y],
                "size_px": [metadata.width_px, metadata.height_px],
                "files": file_hashes,
                "stats": result.stats,
                "warnings": all_warnings,
            }
            (staging / MANIFEST_NAME).write_text(
                json.dumps(manifest, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
            )

            target = self._version_dir(map_id, version)
            created = not target.exists()
            if created:
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.move(str(staging), str(target))
                log.info("맵 %s 버전 %s 저장 (%d 경고)", map_id, version, len(all_warnings))
            else:
                log.info("맵 %s 버전 %s 이미 존재 — 스킵 (멱등)", map_id, version)
            if display_name != current:
                info_path.write_text(
                    json.dumps({"name": display_name}, ensure_ascii=False) + "\n", encoding="utf-8"
                )

            if activate:
                self.activate(map_id, version)
            if created:
                self.prune_versions(map_id)

            return IngestResult(
                map_id=map_id,
                map_uid=uid,
                name=display_name,
                version=version,
                created=created,
                warnings=all_warnings,
                stats=result.stats,
            )

    # -- 조회 --------------------------------------------------------

    def map_ids(self) -> list[str]:
        """맵 id 목록 (버전 파일을 읽지 않는다). 배정 루프처럼 자주 부르는 곳은 list_maps 대신 이것을 쓴다."""
        if not self.root.is_dir():
            return []
        return sorted(p.name for p in self.root.iterdir() if p.is_dir())

    def has_map(self, map_id: str) -> bool:
        return self._map_dir(map_id).is_dir()

    def list_maps(self) -> list[MapSummary]:
        if not self.root.is_dir():
            return []
        out: list[MapSummary] = []
        for map_dir in sorted(p for p in self.root.iterdir() if p.is_dir()):
            out.append(self.get_map(map_dir.name))
        return out

    def get_map(self, map_id: str) -> MapSummary:
        map_dir = self._map_dir(map_id)
        if not map_dir.is_dir():
            raise MapStoreError(f"맵 {map_id} 없음")
        active = self.active_version(map_id)
        versions: list[VersionInfo] = []
        for vdir in sorted(p for p in map_dir.iterdir() if p.is_dir()):
            manifest = _read_manifest(vdir / MANIFEST_NAME)
            versions.append(
                VersionInfo(
                    version=vdir.name,
                    created_at=manifest.get("created_at", ""),
                    is_active=(vdir.name == active),
                )
            )
        versions.sort(key=lambda v: v.created_at)
        return MapSummary(
            map_id=map_id, map_uid=self.map_uid(map_id), name=self.map_name(map_id),
            active_version=active, versions=versions,
        )

    def prune_versions(self, map_id: str, keep: Optional[int] = None) -> list[str]:
        """오래된 버전 폴더를 지우고 지운 버전 목록을 돌려준다. 생성 시각 기준 최근 `keep`(기본 5)개와
        활성 버전은 남긴다. 편집은 항상 최신(활성) 버전 기준이라 지운 버전을 쓰는 곳은 없다."""
        keep = KEEP_VERSIONS if keep is None else keep
        if keep <= 0:
            return []
        with _EDIT_LOCK:
            map_dir = self._map_dir(map_id)
            if not map_dir.is_dir():
                return []
            active = self.active_version(map_id)
            found = []
            for vdir in (p for p in map_dir.iterdir() if p.is_dir()):
                created = _read_manifest(vdir / MANIFEST_NAME).get("created_at", "")
                found.append((created, vdir.name))
            found.sort()
            recent = {name for _, name in found[-keep:]}
            removed = []
            for _, name in found:
                if name in recent or name == active:
                    continue
                shutil.rmtree(map_dir / name, ignore_errors=True)
                _MANIFESTS.pop(str(map_dir / name / MANIFEST_NAME), None)
                removed.append(name)
        if removed:
            log.info("맵 %s 오래된 버전 %d개 삭제 (최근 %d개 + 활성 유지)", map_id, len(removed), keep)
        return removed

    def resolve_version(self, map_id: str, version: Optional[str]) -> str:
        if version:
            if not self._version_dir(map_id, version).is_dir():
                raise MapStoreError(f"맵 {map_id} 에 버전 {version} 없음")
            return version
        active = self.active_version(map_id)
        if not active:
            raise MapStoreError(f"맵 {map_id} 에 활성 버전이 없다 (activate 먼저)")
        return active

    def manifest(self, map_id: str, version: Optional[str] = None) -> dict:
        v = self.resolve_version(map_id, version)
        data = _read_json(self._version_dir(map_id, v) / MANIFEST_NAME)
        if data is None:
            raise MapStoreError(f"{map_id}/{v}: manifest 없음")
        return data

    def file_path(self, map_id: str, filename: str, version: Optional[str] = None) -> Path:
        v = self.resolve_version(map_id, version)
        safe = _safe_filename(filename)
        if safe not in BUNDLE_FILES:
            raise MapStoreError(f"{filename} 는 다운로드 대상이 아니다 (허용: {', '.join(BUNDLE_FILES)})")
        path = self._version_dir(map_id, v) / safe
        if not path.is_file():
            raise MapStoreError(f"{map_id}/{v}/{safe} 없음")
        return path

    def bundle_zip(self, map_id: str, version: Optional[str] = None) -> bytes:
        v = self.resolve_version(map_id, version)
        vdir = self._version_dir(map_id, v)
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
            for name in BUNDLE_FILES:
                path = vdir / name
                if path.is_file():
                    zf.write(path, arcname=name)
        return buf.getvalue()

    def export_zip(self, map_id: str, version: Optional[str] = None,
                   locations: Optional[dict] = None) -> bytes:
        """재업로드할 수 있는 전체 묶음. 최상위 폴더명이 map_id(UUID)다.

        {map_id}/            그 버전의 원본(source/) + map.json + fms_locations.json
        {map_id}/bundle/     로봇이 받는 구워진 파일

        최상위 폴더는 시뮬레이터 `maps/` 에 그대로 풀어 쓸 수 있도록 fms_map.json 을 항상 담는다.
        """
        v = self.resolve_version(map_id, version)
        vdir = self._version_dir(map_id, v)
        source = vdir / SOURCE_DIR
        if not source.is_dir():
            raise MapStoreError("원본 맵이 없어 내보낼 수 없다. 맵을 다시 업로드하세요.")
        manifest = self.manifest(map_id, v)
        info = {"map_id": map_id, "name": self.map_name(map_id), "version": v,
                "despeckle_iterations": manifest.get("despeckle_iterations", 0)}
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
            names = set()
            for path in sorted(source.iterdir()):
                if path.is_file() and path.name not in (MAP_INFO_NAME, LOCATIONS_EXPORT_NAME):
                    zf.write(path, arcname=f"{map_id}/{path.name}")
                    names.add(path.name)
            if FMS_MAP_NAME not in names:  # 벤더 맵: 원본 이미지를 가리키는 메타를 만든다
                meta = MapMetadata.model_validate_json((vdir / FMS_MAP_NAME).read_text(encoding="utf-8"))
                meta = meta.model_copy(update={"image": ingest.pick_image(source)})
                zf.writestr(f"{map_id}/{FMS_MAP_NAME}", meta.model_dump_json(indent=2) + "\n")
            zf.writestr(f"{map_id}/{MAP_INFO_NAME}", json.dumps(info, indent=2, ensure_ascii=False) + "\n")
            zf.writestr(f"{map_id}/{LOCATIONS_EXPORT_NAME}",
                        json.dumps({"locations": locations or {}}, indent=2, ensure_ascii=False) + "\n")
            for name in BUNDLE_FILES:
                if (vdir / name).is_file():
                    zf.write(vdir / name, arcname=f"{map_id}/{BUNDLE_DIR}/{name}")
        return buf.getvalue()

    def verify_integrity(self, map_id: str, version: Optional[str] = None) -> list[str]:
        """manifest 의 sha256 과 실제 파일이 일치하는지. 불일치 목록 반환 (비면 정상)."""
        v = self.resolve_version(map_id, version)
        vdir = self._version_dir(map_id, v)
        manifest = self.manifest(map_id, v)
        problems: list[str] = []
        for name, expected in manifest.get("files", {}).items():
            path = vdir / name
            if not path.is_file():
                problems.append(f"{name}: 파일 없음")
                continue
            if name == ANNOTATIONS_NAME:
                continue  # annotations.json 해시는 map_version 필드를 뺀 값 기준이라 파일과 다름
            if _sha256_file(path) == expected:
                continue
            if name.endswith(".json") and _same_ignoring_newlines(path.read_bytes(), expected):
                continue  # Windows 에서 만든 CRLF 해시를 git 이 LF 로 바꿔 저장한 경우 (내용은 같다)
            problems.append(f"{name}: 해시 불일치")
        return problems

    # -- 활성 버전 ---------------------------------------------------

    def active_version(self, map_id: str) -> Optional[str]:
        marker = self._map_dir(map_id) / ACTIVE_NAME
        if not marker.is_file():
            return None
        return marker.read_text(encoding="utf-8").strip() or None

    def activate(self, map_id: str, version: str) -> None:
        with _EDIT_LOCK:
            if not self._version_dir(map_id, version).is_dir():
                raise MapStoreError(f"맵 {map_id} 에 버전 {version} 없음 — activate 불가")
            marker = self._map_dir(map_id) / ACTIVE_NAME
            temporary = marker.with_suffix(".tmp")
            temporary.write_text(version + "\n", encoding="utf-8")
            temporary.replace(marker)
        log.info("맵 %s 활성 버전 -> %s", map_id, version)

    def edit_zone(self, map_id: str, base_version: str, zone_id: str,
                  zone=None, *, create: bool = False, activate: bool = True) -> IngestResult:
        """구역 한 개를 변경하고 원본 이미지에서 다시 굽는다. None이면 삭제한다.

        이전 baked 이미지를 입력으로 쓰면 삭제한 금지구역이 남으므로 source를 사용한다.
        기존 location과 다른 구역은 보존하며, 오래된 화면의 편집은 거절한다.
        activate=False 면 새 버전만 준비한다 (픽업스테이션처럼 location 저장 후 호출자가 활성화).
        """
        with _EDIT_LOCK:
            if self.active_version(map_id) != base_version:
                raise MapVersionConflict("맵 버전이 변경되었습니다. 새로고침 후 다시 편집하세요.")
            annotations = self.load_annotations(map_id, base_version)
            zones = list(annotations.zones)
            index = next((i for i, z in enumerate(zones) if z.zone_id == zone_id), None)
            if create:
                if index is not None:
                    raise MapStoreError("이미 존재하는 구역 ID입니다.")
                zones.append(zone)
            else:
                if index is None:
                    raise ZoneNotFound("구역을 찾을 수 없습니다.")
                if zone is None:
                    zones.pop(index)
                else:
                    zones[index] = zone

            model = self.load_map_model(map_id, base_version)
            if zone is not None:
                m = model.metadata
                xs, ys = [p.x for p in zone.polygon], [p.y for p in zone.polygon]
                eps = m.resolution * 1e-6
                if (min(xs) < m.origin_x-eps or min(ys) < m.origin_y-eps
                        or max(xs) > m.origin_x + m.width_m+eps
                        or max(ys) > m.origin_y + m.height_m+eps):
                    raise MapStoreError("구역은 맵 범위 안에 있어야 합니다.")
                from common.map_annotations import rectangle_frame
                try:
                    *_,half_width,half_height = rectangle_frame(zone.polygon)
                    width,height = 2*half_width,2*half_height
                except ValueError:
                    width,height = max(xs)-min(xs),max(ys)-min(ys)
                if min(width,height) < m.resolution-eps:
                    raise MapStoreError("구역의 가로·세로는 최소 1픽셀이어야 합니다.")

            source = self._version_dir(map_id, base_version) / SOURCE_DIR
            if not source.is_dir():
                raise MapStoreError("재굽기에 필요한 원본 맵이 없습니다. 맵을 다시 업로드하세요.")
            files = {p.name: p.read_bytes() for p in source.iterdir() if p.is_file()}
            # 기존 인제스트의 벤더 zone 입력을 재사용해 버전/번들 생성 경로를 통일한다.
            files[ingest.ZONE_META_NAME] = json.dumps({"zones": [
                {"id": z.zone_id, "name": z.name, "type": z.type.value,
                 "polygon": [[p.x, p.y] for p in z.polygon],
                 "gates": [g.model_dump() for g in z.gates], "speed_limit": z.speed_limit,
                 "door": z.door.model_dump() if z.door else None} for z in zones
            ]}, ensure_ascii=False).encode("utf-8")
            return self.ingest_upload(
                map_id, files, activate=activate,
                despeckle_iterations=self.manifest(map_id, base_version).get("despeckle_iterations", 0),
            )

    def add_charger(self, map_id: str, base_version: str, charger) -> IngestResult:
        """충전기를 원본에 추가해 새 버전을 준비한다. 목적지 저장 후 호출자가 활성화한다."""
        from fms_server.mapkit.chargers import dump_chargers, read_chargers

        with _EDIT_LOCK:
            if self.active_version(map_id) != base_version:
                raise MapVersionConflict("맵 버전이 변경되었습니다. 새로고침 후 다시 추가하세요.")
            model = self.load_map_model(map_id, base_version)
            if not model.in_bounds(charger.x, charger.y):
                raise MapStoreError("도킹 스테이션은 맵 범위 안에 있어야 합니다.")
            if charger.approach_x is not None and not model.in_bounds(charger.approach_x, charger.approach_y):
                raise MapStoreError("진입 노드는 맵 범위 안에 있어야 합니다.")
            source = self._version_dir(map_id, base_version) / SOURCE_DIR
            if not source.is_dir():
                raise MapStoreError("원본 맵이 없습니다. 맵을 다시 업로드하세요.")
            files = {p.name: p.read_bytes() for p in source.iterdir() if p.is_file()}
            try:
                chargers = read_chargers(json.loads(files.get("chargers.json", b'{"chargers":[]}')))
            except ValueError as exc:
                raise MapStoreError(f"충전기 입력 오류: {exc}") from exc
            if any(c.id == charger.id for c in chargers):
                raise MapStoreError("같은 ID의 도킹 스테이션이 이미 있습니다.")
            chargers.append(charger)
            files["chargers.json"] = dump_chargers(chargers)
            return self.ingest_upload(
                map_id, files, activate=False,
                despeckle_iterations=self.manifest(map_id, base_version).get("despeckle_iterations", 0),
            )

    def charger_entry(self, map_id: str, charger_id: str, version: Optional[str] = None):
        """활성(또는 지정) 버전 원본의 충전기 하나. 없으면 None."""
        from fms_server.mapkit.chargers import read_chargers

        v = self.resolve_version(map_id, version)
        path = self._version_dir(map_id, v) / SOURCE_DIR / "chargers.json"
        if not path.is_file():
            return None
        return next((c for c in read_chargers(json.loads(path.read_text(encoding="utf-8"))) if c.id == charger_id), None)

    def update_charger(self, map_id: str, base_version: str, charger_id: str, *, x: float, y: float,
                       theta: float, entry: Optional[str] = None, approach: Optional[tuple] = None,
                       reset_approach: bool = False) -> IngestResult:
        """충전기의 위치·방향(·진입 방향·진입 노드)을 바꿔 새 버전을 준비한다. 목적지 갱신 후 호출자가 활성화한다.

        approach=(x, y) 는 진입 노드를 직접 정한다. 주지 않으면 지금 값을 둔다. reset_approach 는 기본 위치로 되돌린다.
        """
        from fms_server.mapkit.chargers import dump_chargers, read_chargers

        with _EDIT_LOCK:
            if self.active_version(map_id) != base_version:
                raise MapVersionConflict("맵 버전이 변경되었습니다. 새로고침 후 다시 편집하세요.")
            model = self.load_map_model(map_id, base_version)
            if not model.in_bounds(x, y):
                raise MapStoreError("도킹 스테이션은 맵 범위 안에 있어야 합니다.")
            source = self._version_dir(map_id, base_version) / SOURCE_DIR
            if not source.is_dir():
                raise MapStoreError("원본 맵이 없습니다. 맵을 다시 업로드하세요.")
            files = {p.name: p.read_bytes() for p in source.iterdir() if p.is_file()}
            try:
                chargers = read_chargers(json.loads(files.get("chargers.json", b'{"chargers":[]}')))
            except ValueError as exc:
                raise MapStoreError(f"충전기 입력 오류: {exc}") from exc
            index = next((i for i, c in enumerate(chargers) if c.id == charger_id), None)
            if index is None:
                raise MapStoreError(f"도킹 스테이션 {charger_id!r} 이(가) 이 맵에 없습니다.")
            current = chargers[index]
            changes = {"x": x, "y": y, "theta": theta, "entry": current.entry if entry is None else entry}
            if reset_approach:
                changes.update(approach_x=None, approach_y=None)
            elif approach is not None:
                if not model.in_bounds(approach[0], approach[1]):
                    raise MapStoreError("진입 노드는 맵 범위 안에 있어야 합니다.")
                changes.update(approach_x=float(approach[0]), approach_y=float(approach[1]))
            chargers[index] = current.model_copy(update=changes)
            files["chargers.json"] = dump_chargers(chargers)
            return self.ingest_upload(
                map_id, files, activate=False,
                despeckle_iterations=self.manifest(map_id, base_version).get("despeckle_iterations", 0),
            )

    def list_chargers(self, map_id: str, version: Optional[str] = None):
        """활성(또는 지정) 버전 원본의 충전기 전부."""
        from fms_server.mapkit.chargers import read_chargers

        v = self.resolve_version(map_id, version)
        path = self._version_dir(map_id, v) / SOURCE_DIR / "chargers.json"
        if not path.is_file():
            return []
        return read_chargers(json.loads(path.read_text(encoding="utf-8")))

    def remove_chargers(self, map_id: str, base_version: str, charger_ids) -> IngestResult:
        """충전기들을 원본에서 지워 새 버전을 준비한다. 목적지 삭제 후 호출자가 활성화한다."""
        from fms_server.mapkit.chargers import dump_chargers, read_chargers

        ids = set(charger_ids)
        with _EDIT_LOCK:
            if self.active_version(map_id) != base_version:
                raise MapVersionConflict("맵 버전이 변경되었습니다. 새로고침 후 다시 지우세요.")
            source = self._version_dir(map_id, base_version) / SOURCE_DIR
            if not source.is_dir():
                raise MapStoreError("원본 맵이 없습니다. 맵을 다시 업로드하세요.")
            files = {p.name: p.read_bytes() for p in source.iterdir() if p.is_file()}
            try:
                chargers = read_chargers(json.loads(files.get("chargers.json", b'{"chargers":[]}')))
            except ValueError as exc:
                raise MapStoreError(f"충전기 입력 오류: {exc}") from exc
            missing = ids - {c.id for c in chargers}
            if missing:
                raise MapStoreError(f"도킹 스테이션 {sorted(missing)[0]!r} 이(가) 이 맵에 없습니다.")
            files["chargers.json"] = dump_chargers([c for c in chargers if c.id not in ids])
            return self.ingest_upload(
                map_id, files, activate=False,
                despeckle_iterations=self.manifest(map_id, base_version).get("despeckle_iterations", 0),
            )

    def source_image_path(self, map_id: str, version: Optional[str] = None) -> Path:
        """구역을 굽기 전 원본 항법 이미지 (인제스트가 입력으로 고르는 파일)."""
        v = self.resolve_version(map_id, version)
        source = self._version_dir(map_id, v) / SOURCE_DIR
        if not source.is_dir():
            raise MapStoreError("원본 맵이 없습니다. 맵을 다시 업로드하세요.")
        try:
            metadata, _ = ingest.build_metadata(source)
        except (ValueError, OSError) as exc:
            raise MapStoreError(f"원본 맵을 읽지 못했습니다: {exc}") from exc
        return source / metadata.image

    def edit_pixels(self, map_id: str, base_version: str, rects) -> IngestResult:
        """원본 항법 이미지에 사각형(x, y, width, height 픽셀, color white|black)을 칠해 새 버전을 굽고 활성화한다.

        원본의 다른 파일(생성 맵의 grid.png 등)과 구역·충전기는 그대로다. 이전 버전은 남는다.
        """
        with _EDIT_LOCK:
            if self.active_version(map_id) != base_version:
                raise MapVersionConflict("맵 버전이 변경되었습니다. 새로고침 후 다시 편집하세요.")
            image_path = self.source_image_path(map_id, base_version)
            from PIL import Image

            with Image.open(image_path) as opened:
                image = opened.convert("L")
            before = image.tobytes()
            for r in rects:
                if r.x + r.width > image.width or r.y + r.height > image.height:
                    raise MapStoreError("사각형은 맵 이미지 안에 있어야 합니다.")
                image.paste(255 if r.color == "white" else 0, (r.x, r.y, r.x + r.width, r.y + r.height))
            if image.tobytes() == before:
                raise MapStoreError("바뀐 픽셀이 없습니다.")
            buffer = io.BytesIO()
            image.save(buffer, format="PNG")
            files = {p.name: p.read_bytes() for p in image_path.parent.iterdir() if p.is_file()}
            files[image_path.name] = buffer.getvalue()
            result = self.ingest_upload(
                map_id, files, activate=False,
                despeckle_iterations=self.manifest(map_id, base_version).get("despeckle_iterations", 0),
            )
            if result.version == base_version:
                raise MapStoreError("로봇용 맵이 달라지지 않습니다 (주행금지구역 아래만 바뀌었습니다).")
            self.activate(map_id, result.version)
            return result

    # -- 로드 (FMS 내부에서 site/맵 쓸 때) --------------------------

    def load_annotations(self, map_id: str, version: Optional[str] = None):
        from common.map_annotations import MapAnnotations

        v = self.resolve_version(map_id, version)
        raw = (self._version_dir(map_id, v) / ANNOTATIONS_NAME).read_text(encoding="utf-8")
        return MapAnnotations.model_validate_json(raw)

    def load_map_model(self, map_id: str, version: Optional[str] = None) -> MapModel:
        """버전 폴더는 한 번 만들면 안 바뀌므로 같은 파일(수정 시각)이면 같은 객체를 돌려준다. 호출마다 새로 읽으면
        MapModel 을 키로 캐시하는 쪽(route.path_distances 의 거친 격자)이 매번 다시 계산해 배정 루프가 느려졌다.
        돌려받은 모델은 읽기 전용으로 쓴다."""
        v = self.resolve_version(map_id, version)
        path = self._version_dir(map_id, v) / FMS_MAP_NAME
        try:
            stamp = path.stat().st_mtime_ns
        except OSError:
            return MapModel.load(path)
        hit = _MODELS.get(str(path))
        if hit is not None and hit[0] == stamp:
            return hit[1]
        model = MapModel.load(path)
        if len(_MODELS) >= 6:
            _MODELS.clear()
        _MODELS[str(path)] = (stamp, model)
        return model


# =============================================================================
# 헬퍼
# =============================================================================

def _same_ignoring_newlines(data: bytes, expected: str) -> bool:
    """텍스트 파일의 해시가 줄바꿈(LF/CRLF)만 다르게 계산된 것과 같은지."""
    lf = data.replace(b"\r\n", b"\n")
    return expected in (_sha256_bytes(lf), _sha256_bytes(lf.replace(b"\n", b"\r\n")))


def _compute_version(file_hashes: dict[str, str]) -> str:
    joined = "\n".join(f"{name}:{file_hashes[name]}" for name in sorted(file_hashes))
    return hashlib.sha256(joined.encode("utf-8")).hexdigest()[:12]


def _check_id(value: str) -> None:
    if not value or "/" in value or "\\" in value or value in (".", "..") or value.startswith("."):
        raise MapStoreError(f"허용되지 않는 식별자: {value!r}")


def _safe_filename(name: str) -> str:
    base = Path(name).name
    if not base or base.startswith("."):
        raise MapStoreError(f"허용되지 않는 파일명: {name!r}")
    return base


def expand_zip(data: bytes) -> dict[str, bytes]:
    """업로드한 zip 을 {파일명: 내용} 으로 편다.

    파일이 모두 한 폴더 안에 있으면 그 폴더를 벗긴다. 하위 폴더(`bundle/` 등)와 숨김 파일은 버린다.
    """
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as zf:
            infos = [i for i in zf.infolist() if not i.is_dir()
                     and not any(p.startswith(".") or p == "__MACOSX" for p in i.filename.split("/"))]
            if sum(i.file_size for i in infos) > MAX_ZIP_BYTES:
                raise MapStoreError("zip 을 푼 크기가 너무 크다 (200 MB 이하)")
            parts = [i.filename.split("/") for i in infos]
            strip = 1 if parts and all(len(p) > 1 and p[0] == parts[0][0] for p in parts) else 0
            return {p[strip]: zf.read(i) for i, p in zip(infos, parts) if len(p) == strip + 1}
    except (zipfile.BadZipFile, RuntimeError, NotImplementedError) as exc:
        raise MapStoreError(f"zip 을 읽지 못했다: {exc}") from None


def _rename_map_meta(data: bytes, name: str) -> bytes:
    try:
        meta = json.loads(data)
        meta["name"] = name
    except (ValueError, TypeError):
        return data  # grid_cfg.grid 가 우선인 벤더 맵에 섞인 파일은 그대로 둔다
    return (json.dumps(meta, indent=2, ensure_ascii=False) + "\n").encode("utf-8")


_MANIFESTS: dict[str, tuple[int, dict]] = {}
_MODELS: dict[str, tuple[int, MapModel]] = {}


def _read_manifest(path: Path) -> dict:
    """버전 manifest (파일 수정 시각이 같으면 캐시). 맵을 편집할 때마다 버전이 하나씩 늘어 cleanroom2 는 400개 가까이
    된다. get_map 이 매번 전부 읽느라 배정 루프(대기 작업마다 맵 목록 확인)와 교통 조회가 초 단위로 밀렸다."""
    try:
        stamp = path.stat().st_mtime_ns
    except OSError:
        return {}
    key = str(path)
    hit = _MANIFESTS.get(key)
    if hit is not None and hit[0] == stamp:
        return hit[1]
    data = _read_json(path) or {}
    _MANIFESTS[key] = (stamp, data)
    return data


def _read_json(path: Path) -> Optional[dict]:
    if not path.is_file():
        return None
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError:
        return None
