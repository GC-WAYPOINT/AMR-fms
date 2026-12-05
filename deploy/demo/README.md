# Docker Compose 상시 시연 환경

`broker`, `fms`, `robot-001`을 함께 실행한다. MQTT 1883은 Compose 내부에만 두고 FMS 8000만 공개한다.
서비스는 `restart: unless-stopped`로 VM 재부팅 뒤 자동 복구하며 FMS와 브로커 데이터는 named volume에 남는다.

## 로컬 검증

두 리포가 같은 폴더에 나란히 있어야 한다.

```bash
cd AMR-fms/deploy/demo
docker compose -f compose.local.yml up --build -d
docker compose -f compose.local.yml ps
curl http://localhost:8000/health
docker compose -f compose.local.yml logs -f robot-001
```

## GCP

1. FMS 이미지는 `deploy/demo/fms.Dockerfile`, 로봇 이미지는 AMR-simulator를 build context로 하고
   `deploy/demo/robot.Dockerfile`을 사용해 Artifact Registry에 올린다.
2. VM 서비스 계정에는 Artifact Registry Reader만 부여한다.
3. 아래 스크립트는 VM 생성·파일 복사·Compose 기동을 수행한다. 실제 실행 전 방화벽에서 TCP 8000의
   소스를 시연자 IP로 제한한다. 스크립트는 자동 실행되지 않는다.

```bash
PROJECT_ID=... ZONE=asia-northeast3-a \
FMS_IMAGE=asia-northeast3-docker.pkg.dev/.../fms:v1 \
ROBOT_IMAGE=asia-northeast3-docker.pkg.dev/.../robot:v1 \
./deploy/demo/create_gcp_vm.sh
```

중지할 때는 VM 안에서 `docker compose -f /tmp/amr-demo/compose.gcp.yml down`을 실행한다.
데이터까지 지울 때만 `down -v`를 사용한다.
