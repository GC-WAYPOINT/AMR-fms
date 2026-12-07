"""#2: 기존 활성 맵을 바꾸기 전에 목적지와 좌표계 변경을 확인한다."""


def activation_warnings(registry, site_id, map_id, version):
    maps=registry.map_store(site_id)
    maps.resolve_version(map_id,version)
    current=maps.active_version(map_id)
    candidate=maps.load_map_model(map_id,version)
    warnings=[]
    if current and current!=version:
        before=maps.load_map_model(map_id,current).metadata
        after=candidate.metadata
        fields=('resolution','origin_x','origin_y','width_px','height_px')
        if any(getattr(before,k)!=getattr(after,k) for k in fields):
            warnings.append('맵 해상도·원점·크기가 변경되었습니다. 목적지 좌표를 다시 확인하세요.')
    locations=registry.location_store(site_id)
    for loc in locations.list():
        if loc.map_id==map_id:
            warnings.extend(f'목적지 {loc.name}: {message}' for message in
                locations._pose_warnings(map_id,loc.x,loc.y,version=version,model=candidate))
    return warnings
