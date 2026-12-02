#!/usr/bin/env python3
"""옛 맵(관리자 map_id 폴더)을 UUID 맵으로 바꾼다. FMS 서버를 끈 상태에서 한 번 실행한다.

    .venv/bin/python tools/migrate_map_uuid.py --dry-run     # 바뀔 내용만 출력 (리포 루트에서)
    .venv/bin/python tools/migrate_map_uuid.py               # data_root 백업 후 변환

바꾸는 것: 맵 폴더 이름, `map.json`(옛 id 를 표시 이름으로), 각 버전의 fms_map.json /
annotations.json / manifest.json / source/fms_map.json, 그리고 현장 JSON·traffic.json 의 참조.
버전 문자열은 그대로 둔다(작업 기록이 가리킨다). `events.db` 의 이력은 고치지 않는다.
이미 UUID 인 맵은 건너뛰므로 다시 실행해도 된다.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import re
import shutil
import sys
import uuid
from datetime import datetime
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))

from common.map_annotations import MapAnnotations  # noqa: E402
from fms_server.mapkit import store as S  # noqa: E402

MAP_KEYS = ("map_id", "map", "from_map", "to_map")


def is_uuid(value: str) -> bool:
    try:
        return str(uuid.UUID(value)) == value
    except ValueError:
        return False


def old_uid(site: str, map_id: str) -> str:
    return hashlib.sha256(f"{site}/{map_id}".encode("utf-8")).hexdigest()[:24]


class Renames:
    """참조 치환 규칙. `ids` 는 한 현장 안의 {옛 map_id: 새 id}, 나머지는 전 현장 공통."""

    def __init__(self, all_ids: dict[tuple[str, str], str]) -> None:
        self.uids = {old_uid(site, old): new for (site, old), new in all_ids.items()}
        self.paths = [(re.compile(rf"(?<![\w/-]){re.escape(f'{site}/{old}')}(?=$|:)"), f"{site}/{new}")
                      for (site, old), new in all_ids.items()]

    def text(self, value: str) -> str:
        if value in self.uids:
            return self.uids[value]
        for pattern, new in self.paths:
            value = pattern.sub(lambda _: new, value)
        return value

    def walk(self, node, ids: dict[str, str], key: str = ""):
        if isinstance(node, dict):
            return {self.text(k): self.walk(v, ids, k) for k, v in node.items()}
        if isinstance(node, list):
            return [self.walk(v, ids, key) for v in node]
        if isinstance(node, str):
            if (key in MAP_KEYS or key == "map_ids") and node in ids:
                return ids[node]
            return self.text(node)
        return node


def dump(path: Path, data) -> None:
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    tmp.replace(path)


def convert_version(vdir: Path, site: str, new: str, name: str) -> None:
    meta_path = vdir / S.FMS_MAP_NAME
    meta = json.loads(meta_path.read_text(encoding="utf-8"))
    meta["name"] = new
    dump(meta_path, meta)

    ann_path = vdir / S.ANNOTATIONS_NAME
    ann = MapAnnotations.model_validate_json(ann_path.read_text(encoding="utf-8"))
    ann = ann.model_copy(update={"map_id": new})
    ann_path.write_text(ann.model_dump_json(indent=2) + "\n", encoding="utf-8")

    source = vdir / S.SOURCE_DIR / S.FMS_MAP_NAME
    if source.is_file():
        source.write_bytes(S._rename_map_meta(source.read_bytes(), new))

    manifest_path = vdir / S.MANIFEST_NAME
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    manifest.update(map_id=new, map_uid=new, site_id=site, name=name)
    hashed = ann.model_dump()
    hashed["map_version"] = ""
    manifest["files"][S.FMS_MAP_NAME] = S._sha256_file(meta_path)
    manifest["files"][S.ANNOTATIONS_NAME] = S._sha256_bytes(
        json.dumps(hashed, sort_keys=True).encode("utf-8"))
    dump(manifest_path, manifest)


def migrate(data_root: Path, *, dry_run: bool = False, log=print) -> dict[tuple[str, str], str]:
    """{(site, 옛 id): 새 id} 를 돌려준다."""
    sites = sorted(p for p in (data_root / "sites").glob("*") if p.is_dir())
    all_ids = {(site.name, m.name): str(uuid.uuid4())
               for site in sites for m in sorted((site / "maps").glob("*"))
               if m.is_dir() and not is_uuid(m.name)}
    if not all_ids:
        log("바꿀 맵이 없다.")
        return {}
    for (site, old), new in all_ids.items():
        log(f"맵 {site}/{old} -> {new}")

    # 참조 파일은 먼저 전부 읽어 치환해 본다 (깨진 JSON 이 있으면 아무것도 쓰기 전에 멈춘다).
    renames = Renames(all_ids)
    changes: list[tuple[Path, object]] = []
    targets = [(p, {}) for p in sorted(data_root.glob("*.json"))]
    for site in sites:
        ids = {old: new for (s, old), new in all_ids.items() if s == site.name}
        targets += [(p, ids) for p in sorted(site.glob("*.json"))]
    for path, ids in targets:
        before = json.loads(path.read_text(encoding="utf-8"))
        after = renames.walk(before, ids)
        if after != before:
            changes.append((path, after))
            log(f"참조 갱신: {path.relative_to(data_root)}")
    if dry_run:
        log("dry-run: 아무것도 바꾸지 않았다.")
        return all_ids

    backup = data_root.with_name(f"{data_root.name}.backup-{datetime.now():%Y%m%d-%H%M%S}")
    shutil.copytree(data_root, backup)
    log(f"백업: {backup}")

    for (site, old), new in all_ids.items():
        map_dir = data_root / "sites" / site / "maps" / old
        info = S._read_json(map_dir / S.MAP_INFO_NAME) or {}
        name = info.get("name") or old
        for vdir in sorted(p for p in map_dir.iterdir() if p.is_dir()):
            convert_version(vdir, site, new, name)
        dump(map_dir / S.MAP_INFO_NAME, {"name": name})
        map_dir.rename(map_dir.with_name(new))
    for path, data in changes:
        dump(path, data)
    log("완료. 로봇은 다음 SET_MAP 에서 맵을 다시 받는다.")
    return all_ids


def main() -> int:
    ap = argparse.ArgumentParser(description="옛 맵을 UUID 맵으로 변환한다 (FMS 서버를 끄고 실행)")
    ap.add_argument("--data-root", type=Path, default=REPO / "fms_server" / "maps",
                    help="FMS_DATA_ROOT (기본 fms_server/maps)")
    ap.add_argument("--dry-run", action="store_true", help="바뀔 내용만 출력")
    a = ap.parse_args()
    if not (a.data_root / "sites").is_dir():
        print(f"{a.data_root}: sites 폴더가 없다", file=sys.stderr)
        return 1
    migrate(a.data_root.resolve(), dry_run=a.dry_run)
    return 0


if __name__ == "__main__":
    sys.exit(main())
