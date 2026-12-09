#!/usr/bin/env python3
"""리포의 `site_maps/<현장>/<map_id>/` (활성 버전만 담은 맵 폴더)를 FMS 데이터 폴더로 복사한다.

    .venv/bin/python tools/restore_site_maps.py [--data-root fms_server/maps] [--site learn_vendor] [--force]

다른 PC 에서 FMS 를 처음 띄울 때 한 번 실행한다 (FMS 는 꺼 둔다). 이미 있는 맵 폴더는 `--force` 가 없으면 건너뛴다.
현장 자체(`sites/<현장>/site.json`)가 없으면 만들고, `site_maps/<현장>/locations.json` 이 있으면 목적지도 합친다. 존은 맵 안에 있어 같이 온다. 로봇 등록은 옮기지 않는다.
리포 루트에서 실행한다. 맵 갱신본을 리포에 넣을 때는 반대로 `fms_server/maps/sites/<현장>/maps/<map_id>/` 에서
`map.json`, `active`, 활성 버전 폴더만 `site_maps/` 로 복사한다.
"""
from __future__ import annotations

import argparse
import json
import shutil
from datetime import datetime, timezone
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--data-root", default=str(REPO / "fms_server" / "maps"), help="FMS_DATA_ROOT")
    ap.add_argument("--site", help="이 현장만 (기본: site_maps 의 모든 현장)")
    ap.add_argument("--force", action="store_true", help="이미 있는 맵 폴더를 덮어쓴다")
    a = ap.parse_args()

    root = Path(a.data_root)
    src_root = REPO / "site_maps"
    done = 0
    for site_dir in sorted(p for p in src_root.iterdir() if p.is_dir()):
        if a.site and site_dir.name != a.site:
            continue
        site_path = root / "sites" / site_dir.name
        site_json = site_path / "site.json"
        if not site_json.is_file():
            site_path.mkdir(parents=True, exist_ok=True)
            site_json.write_text(json.dumps({
                "site_id": site_dir.name, "name": site_dir.name,
                "created_at": datetime.now(timezone.utc).isoformat(), "robots": {},
            }, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
            print(f"현장 {site_dir.name} 생성")
        saved = site_dir / "locations.json"
        if saved.is_file():                      # 목적지: 이름이 같으면 덮어쓰지 않고(--force 면 덮어씀) 없는 것만 합친다
            target = site_path / "locations.json"
            have = json.loads(target.read_text(encoding="utf-8")) if target.is_file() else {"locations": {}}
            add = json.loads(saved.read_text(encoding="utf-8")).get("locations", {})
            new = {k: v for k, v in add.items() if a.force or k not in have["locations"]}
            if new:
                have["locations"].update(new)
                target.write_text(json.dumps(have, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
            print(f"목적지 {len(new)}개 합침 ({site_dir.name})")
        for map_dir in sorted(p for p in site_dir.iterdir() if p.is_dir()):
            dest = site_path / "maps" / map_dir.name
            name = json.loads((map_dir / "map.json").read_text(encoding="utf-8")).get("name", "")
            if dest.exists():
                if not a.force:
                    print(f"건너뜀 (이미 있음): {site_dir.name}/{map_dir.name} {name}")
                    continue
                shutil.rmtree(dest)
            shutil.copytree(map_dir, dest)
            done += 1
            print(f"복사: {site_dir.name}/{map_dir.name} {name} (활성 {(map_dir / 'active').read_text().strip()})")
    print(f"{done}개 복사")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
