"""맵 픽셀 편집 API: 원본 이미지에 칠하고 새 버전을 굽는다."""
from __future__ import annotations

import io

import numpy as np
from PIL import Image

from fms_server.tests.test_zones_api import BASE, rectangle, setup  # noqa: F401  (setup 은 fixture)


def paint(x, y, width, height, color='black'):
    return dict(x=x, y=y, width=width, height=height, color=color)


def source(client, **params):
    r = client.get(BASE+'/pixels/image', params=params)
    assert r.status_code == 200, r.text
    return np.array(Image.open(io.BytesIO(r.content)).convert('L'))


def test_paint_black_then_white(setup):  # noqa: F811
    client, store, version, notifications = setup
    # 구역은 편집 뒤에도 남고, 굽기 전 원본에는 칠해지지 않는다.
    version = client.post(BASE+'/zones', json=rectangle(version)).json()['version']
    assert (source(client) == 255).all()
    r = client.post(BASE+'/pixels', json=dict(base_version=version, rects=[
        paint(40, 30, 3, 2), paint(41, 30, 1, 1, 'white')]))
    assert r.status_code == 200, r.text
    saved = r.json()
    assert saved['version'] != version and store.active_version('hall') == saved['version']
    assert saved['notified_robots'] == ['AMR-001']
    expected = np.full((60, 80), 255, dtype=np.uint8)
    expected[30:32, 40:43] = 0
    expected[30, 41] = 255
    assert np.array_equal(source(client), expected)
    model = store.load_map_model('hall')
    codes = model.classify_grid()
    assert codes[30, 40] == 0 and codes[30, 41] == 2 and codes[31, 42] == 0
    assert not model.is_free(.5, .5)   # 주행금지구역
    assert len(store.load_annotations('hall').zones) == 2
    assert (source(client, version=version) == 255).all()   # 이전 버전은 그대로
    assert store.verify_integrity('hall') == []
    assert len(notifications) == 2


def test_reports_blocked_location(setup):  # noqa: F811
    client, _, version, _ = setup
    # location '작업대' (5, 2) = 픽셀 (60, 40)
    r = client.post(BASE+'/pixels', json=dict(base_version=version, rects=[paint(58, 38, 5, 5)]))
    assert r.status_code == 200, r.text
    assert r.json()['blocked_points'] == ['작업대']


def test_rejects_bad_requests(setup):  # noqa: F811
    client, store, version, notifications = setup
    def post(rects, base=version):
        return client.post(BASE+'/pixels', json=dict(base_version=base, rects=rects)).status_code
    assert post([paint(79, 0, 2, 1)]) == 422                # 맵 밖
    assert post([paint(0, 0, 0, 1)]) == 422
    assert post([paint(0, 0, 1, 1, 'gray')]) == 422
    assert post([]) == 422
    assert post([paint(0, 0, 1, 1, 'white')]) == 422        # 바뀌는 픽셀 없음
    assert post([paint(0, 0, 1, 1)], 'stale') == 409
    assert store.active_version('hall') == version and not notifications


def test_change_only_under_prohibit_zone_is_rejected(setup):  # noqa: F811
    client, store, version, _ = setup
    version = client.post(BASE+'/zones', json=rectangle(version)).json()['version']
    # 구역 x 0..1, y 0..1 = 픽셀 10..20, 20..30
    r = client.post(BASE+'/pixels', json=dict(base_version=version, rects=[paint(13, 23, 2, 2)]))
    assert r.status_code == 422, r.text
    assert store.active_version('hall') == version
