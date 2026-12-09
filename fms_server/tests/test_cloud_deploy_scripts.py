"""외부 계정 없이 GCP·GCS 배포 스크립트의 실제 명령 흐름을 검증한다."""
from __future__ import annotations

import json
import hashlib
import os
from pathlib import Path
import shutil
import subprocess


ROOT = Path(__file__).resolve().parents[2]


def _command(directory: Path, name: str, body: str) -> None:
    path = directory / name
    path.write_text("#!/bin/sh\nset -eu\n" + body + "\n", encoding="utf-8")
    path.chmod(0o755)


def _environment(tmp_path: Path) -> tuple[dict[str, str], Path, Path]:
    fake_bin = tmp_path / "bin"
    fake_bin.mkdir()
    call_log = tmp_path / "calls.log"
    env = os.environ.copy()
    env.update({
        "PATH": f"{fake_bin}{os.pathsep}{env['PATH']}",
        "CALL_LOG": str(call_log),
    })
    return env, fake_bin, call_log


def _run(script: Path, env: dict[str, str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["sh", str(script)], env=env, text=True,
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, check=False,
    )


def test_spot_vm_creation_uses_restartable_ubuntu_runtime(tmp_path):
    env, fake_bin, calls = _environment(tmp_path)
    _command(fake_bin, "gcloud", "printf '%s\\n' \"$*\" >> \"$CALL_LOG\"")
    env.update({
        "PROJECT_ID": "demo-project", "ZONE": "asia-northeast3-a",
        "BUCKET": "amr-training", "IMAGE_URI": "asia-docker.pkg.dev/p/r/train:v1",
        "TRAIN_CMD": "python -m ai.train_congestion --data /workspace/datasets/v1",
        "SERVICE_ACCOUNT": "trainer@demo-project.iam.gserviceaccount.com",
    })

    result = _run(ROOT / "deploy" / "ai" / "create_spot_vm.sh", env)

    assert result.returncode == 0, result.stderr
    command = calls.read_text(encoding="utf-8")
    assert "compute instances create amr-ai-train" in command
    assert "--provisioning-model=SPOT" in command
    assert "--instance-termination-action=STOP" in command          # 선점돼도 디스크를 남겨 다시 켜면 잇는다 (AIS-17)
    assert "sync_sec=60" in command and "keep_on_failure=false" in command
    assert "--image-family=ubuntu-2404-lts-amd64" in command
    assert "--boot-disk-size=50GB" in command
    assert "--service-account=trainer@demo-project.iam.gserviceaccount.com" in command


def _onnx_artifacts(model: Path, *, kind: str = "anomaly", content: bytes = b"onnx") -> None:
    (model / "model.onnx").write_bytes(content)
    digest = hashlib.sha256(content).hexdigest()
    (model / "model.onnx.sha256").write_text(digest + "\n", encoding="utf-8")
    (model / "onnx.json").write_text(
        json.dumps({"kind": kind, "sha256": digest}), encoding="utf-8",
    )


def test_accepted_onnx_model_uploads_to_versioned_gcs_path(tmp_path):
    env, fake_bin, calls = _environment(tmp_path)
    _command(fake_bin, "gcloud", "printf '%s\\n' \"$*\" >> \"$CALL_LOG\"")
    model = tmp_path / "models" / "anomaly" / "v2"
    model.mkdir(parents=True)
    (model / "model.pt").write_bytes(b"torchscript")
    (model / "model_card.json").write_text(
        json.dumps({"accepted": True, "kind": "anomaly"}), encoding="utf-8",
    )
    _onnx_artifacts(model)
    env.update({"BUCKET": "amr-models", "MODEL_DIR": str(model)})

    result = _run(ROOT / "deploy" / "ai" / "upload_model.sh", env)

    assert result.returncode == 0, result.stderr
    destination = "gs://amr-models/models/anomaly/v2"
    assert destination in result.stdout
    assert f"storage rsync {model} {destination}" in calls.read_text(encoding="utf-8")


def test_unaccepted_model_is_rejected_before_cloud_call(tmp_path):
    env, fake_bin, calls = _environment(tmp_path)
    _command(fake_bin, "gcloud", "printf '%s\\n' \"$*\" >> \"$CALL_LOG\"")
    model = tmp_path / "models" / "battery" / "candidate"
    model.mkdir(parents=True)
    (model / "model.joblib").write_bytes(b"model")
    (model / "model_card.json").write_text(
        json.dumps({"accepted": False, "kind": "battery"}), encoding="utf-8",
    )
    _onnx_artifacts(model, kind="battery")
    env.update({"BUCKET": "amr-models", "MODEL_DIR": str(model)})

    result = _run(ROOT / "deploy" / "ai" / "upload_model.sh", env)

    assert result.returncode != 0
    assert "accepted=true" in result.stderr
    assert not calls.exists()


def test_tampered_onnx_model_is_rejected_before_cloud_call(tmp_path):
    env, fake_bin, calls = _environment(tmp_path)
    _command(fake_bin, "gcloud", "printf '%s\\n' \"$*\" >> \"$CALL_LOG\"")
    model = tmp_path / "models" / "congestion" / "v2"
    model.mkdir(parents=True)
    (model / "model_card.json").write_text(
        json.dumps({"accepted": True, "kind": "congestion"}), encoding="utf-8",
    )
    _onnx_artifacts(model, kind="congestion")
    (model / "model.onnx").write_bytes(b"tampered")
    env.update({"BUCKET": "amr-models", "MODEL_DIR": str(model)})

    result = _run(ROOT / "deploy" / "ai" / "upload_model.sh", env)

    assert result.returncode != 0
    assert "SHA-256" in result.stderr
    assert not calls.exists()


def test_spot_startup_downloads_runs_uploads_and_shuts_down(tmp_path):
    env, fake_bin, calls = _environment(tmp_path)
    for command in ("gcloud", "docker", "systemctl", "shutdown"):
        _command(fake_bin, command, "printf '%s %s\\n' \"$(basename \"$0\")\" \"$*\" >> \"$CALL_LOG\"")
    _command(fake_bin, "curl", """
case "$*" in
  */bucket) printf '%s' 'amr-training' ;;
  */image_uri) printf '%s' 'asia-docker.pkg.dev/p/r/train:v1' ;;
  */train_cmd) printf '%s' 'python -m ai.train_congestion --data /workspace/datasets/v1' ;;
  *) exit 1 ;;
esac
""")
    root = tmp_path / "training"
    env["AMR_TRAINING_ROOT"] = str(root)

    result = _run(ROOT / "deploy" / "ai" / "startup.sh", env)

    assert result.returncode == 0, result.stderr
    command_log = calls.read_text(encoding="utf-8")
    assert "gcloud storage rsync gs://amr-training/checkpoints" in command_log
    assert "docker pull asia-docker.pkg.dev/p/r/train:v1" in command_log
    assert "docker run --rm" in command_log
    assert f"gcloud storage rsync {root / 'output'} gs://amr-training/output" in command_log
    assert "shutdown -h now" in command_log


def test_demo_vm_reuses_instance_and_runs_remote_compose(tmp_path):
    env, fake_bin, calls = _environment(tmp_path)
    _command(fake_bin, "gcloud", """
printf '%s\n' "$*" >> "$CALL_LOG"
case "$*" in
  *"instances describe"*"--format="*) printf '%s\n' '203.0.113.10' ;;
esac
""")
    env.update({
        "PROJECT_ID": "demo-project", "ZONE": "asia-northeast3-a",
        "FMS_IMAGE": "asia-docker.pkg.dev/p/r/fms:v1",
        "ROBOT_IMAGE": "asia-docker.pkg.dev/p/r/robot:v1",
    })

    result = _run(ROOT / "deploy" / "demo" / "create_gcp_vm.sh", env)

    assert result.returncode == 0, result.stderr
    command_log = calls.read_text(encoding="utf-8")
    assert "compute instances create" not in command_log
    assert "compute scp" in command_log and "compute ssh" in command_log
    assert "FMS_PUBLIC_URL='http://203.0.113.10:8000'" in command_log
    assert "FMS: http://203.0.113.10:8000" in result.stdout


def test_remote_demo_logs_in_and_starts_compose(tmp_path):
    env, fake_bin, calls = _environment(tmp_path)
    _command(fake_bin, "docker", "exit 0")
    _command(fake_bin, "sudo", "printf 'sudo %s\\n' \"$*\" >> \"$CALL_LOG\"")
    _command(fake_bin, "curl", """
case "$*" in
  *metadata.google.internal*) printf '%s' '{"access_token":"token"}' ;;
  *) exit 0 ;;
esac
""")
    work = tmp_path / "remote"
    work.mkdir()
    for name in ("remote_up.sh", "compose.gcp.yml"):
        shutil.copy2(ROOT / "deploy" / "demo" / name, work / name)
    env.update({
        "FMS_IMAGE": "asia-docker.pkg.dev/p/r/fms:v1",
        "ROBOT_IMAGE": "asia-docker.pkg.dev/p/r/robot:v1",
        "FMS_PUBLIC_URL": "http://203.0.113.10:8000",
    })

    result = _run(work / "remote_up.sh", env)

    assert result.returncode == 0, result.stderr
    command_log = calls.read_text(encoding="utf-8")
    assert "docker login -u oauth2accesstoken --password-stdin" in command_log
    assert "docker compose --env-file .env -f compose.gcp.yml pull" in command_log
    assert "docker compose --env-file .env -f compose.gcp.yml up -d --remove-orphans" in command_log
    assert "FMS_PUBLIC_URL=http://203.0.113.10:8000" in (work / ".env").read_text(encoding="utf-8")
