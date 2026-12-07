from pathlib import Path

from fastapi import FastAPI
from fastapi.testclient import TestClient

from fms_server.main import _mount_react_ui, app


ROOT = Path(__file__).resolve().parents[2]


def test_root_still_serves_existing_control_ui():
    client = TestClient(app)
    try:
        response = client.get("/")
    finally:
        client.close()

    assert response.status_code == 200
    assert "<title>FMS · 실시간 맵</title>" in response.text


def test_react_without_build_returns_instructions_instead_of_server_error(tmp_path):
    test_app = FastAPI()
    _mount_react_ui(test_app, tmp_path / "missing-dist")

    with TestClient(test_app) as client:
        response = client.get("/react/")

    assert response.status_code == 503
    assert "npm ci &amp;&amp; npm run build" in response.text


def test_react_serves_build_index_when_dist_exists(tmp_path):
    dist = tmp_path / "dist"
    dist.mkdir()
    (dist / "index.html").write_text("<html><title>Built React</title></html>", encoding="utf-8")
    test_app = FastAPI()
    _mount_react_ui(test_app, dist)

    with TestClient(test_app) as client:
        response = client.get("/react/")

    assert response.status_code == 200
    assert "<title>Built React</title>" in response.text


def test_ai_prediction_views_and_model_actions_are_wired():
    html = (ROOT / "fms_server/static/admin.html").read_text(encoding="utf-8")
    fms_js = (ROOT / "fms_server/static/fms.js").read_text(encoding="utf-8")
    robot_js = (ROOT / "fms_server/static/robot-details.js").read_text(encoding="utf-8")
    models = (ROOT / "frontend/src/ModelsPage.jsx").read_text(encoding="utf-8")

    assert 'data-layer="heatmap"' in html
    assert "/congestion-heatmap" in fms_js and "/battery-remaining" in fms_js
    assert "remaining_drive_s" in robot_js and "남은 주행" in robot_js
    assert "/ai/models/activate" in models and "/ai/models/rollback" in models
    assert "/ai/models/reload" in models
