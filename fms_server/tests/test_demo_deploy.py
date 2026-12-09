"""INF-04 Compose 시연 배포 파일의 안전 기본값 시험."""
from pathlib import Path

import yaml


ROOT = Path(__file__).resolve().parents[2]
DEMO = ROOT / "deploy" / "demo"


def test_compose_keeps_mqtt_internal_and_restarts_services():
    for name in ("compose.local.yml", "compose.gcp.yml"):
        text = (DEMO / name).read_text(encoding="utf-8")
        assert "broker:" in text and "fms:" in text and "robot-001:" in text
        assert text.count("restart: unless-stopped") == 3
        assert '"1883:1883"' not in text
        assert "fms-data:" in text and "mqtt-data:" in text
        assert "condition: service_healthy" in text


def test_compose_yaml_has_resolvable_services_volumes_and_build_contexts():
    local = yaml.safe_load((DEMO / "compose.local.yml").read_text(encoding="utf-8"))
    cloud = yaml.safe_load((DEMO / "compose.gcp.yml").read_text(encoding="utf-8"))
    for document in (local, cloud):
        services = document["services"]
        assert set(services) == {"broker", "fms", "robot-001"}
        assert "ports" not in services["broker"]
        assert services["fms"]["depends_on"]["broker"]["condition"] == "service_healthy"
        assert services["robot-001"]["depends_on"]["fms"]["condition"] == "service_healthy"
        assert set(document["volumes"]) == {"fms-data", "mqtt-data"}

    fms_build = local["services"]["fms"]["build"]
    fms_context = (DEMO / fms_build["context"]).resolve()
    assert fms_context == ROOT
    assert (fms_context / fms_build["dockerfile"]).is_file()

    robot_build = local["services"]["robot-001"]["build"]
    robot_context = (DEMO / robot_build["context"]).resolve()
    assert robot_context == ROOT.parent / "AMR-simulator"
    assert (robot_context / robot_build["dockerfile"]).resolve().is_file()


def test_container_images_do_not_copy_local_secrets():
    fms = (DEMO / "fms.Dockerfile").read_text(encoding="utf-8")
    robot = (DEMO / "robot.Dockerfile").read_text(encoding="utf-8")
    assert "COPY . /app" not in fms
    assert "USER fms" in fms and "USER robot" in robot
    assert "HEALTHCHECK" in fms


def test_gcp_script_requires_explicit_project_images_and_zone():
    script = (DEMO / "create_gcp_vm.sh").read_text(encoding="utf-8")
    for variable in ("PROJECT_ID", "ZONE", "FMS_IMAGE", "ROBOT_IMAGE"):
        assert f'${{{variable}:?' in script
    assert "gcloud compute instances create" in script
    assert "gcloud compute scp" in script


def test_ai_upload_requires_verified_onnx_artifact():
    script = (ROOT / "deploy" / "ai" / "upload_model.sh").read_text(encoding="utf-8")
    assert "model.onnx" in script and "model.onnx.sha256" in script and "onnx.json" in script
