from fastapi.testclient import TestClient

from fms_server.main import app


def test_root_still_serves_existing_control_ui():
    client = TestClient(app)
    try:
        response = client.get("/")
    finally:
        client.close()

    assert response.status_code == 200
    assert "<title>FMS · 실시간 맵</title>" in response.text
