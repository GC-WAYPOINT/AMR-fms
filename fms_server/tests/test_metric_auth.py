"""API-090 조회와 실험 지표 저장의 실제 HTTP 권한."""
from fms_server.tests.test_auth import secured  # noqa: F401


def test_kpi_operator_and_run_metric_admin(secured):
    client, headers = secured
    kpi = "/api/v1/metrics/kpi?site_id=hq"
    url = "/api/v1/experiments/runs/missing/metrics"
    scope = {"site_id": "hq", "robot_ids": ["R1"]}
    assert client.get(kpi).status_code == 401
    assert client.get(kpi, headers=headers["viewer"]).status_code == 403
    assert client.get(kpi, headers=headers["operator"]).status_code == 200
    assert client.get(url, headers=headers["operator"]).status_code == 403
    assert client.post(url, json=scope, headers=headers["operator"]).status_code == 403
    assert client.post(url, json=scope, headers=headers["admin"]).status_code == 404
