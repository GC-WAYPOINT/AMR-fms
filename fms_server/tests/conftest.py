"""테스트 격리. `fms_server.config` 가 import 될 때 환경변수를 읽으므로 여기서 먼저 정한다.

- MQTT: 개발 중 로컬 브로커(1883)와 로봇이 떠 있어도 테스트가 그 state 를 받지 않게
  아무도 안 듣는 포트로 돌린다 (connect_async 라 연결 실패해도 서버는 뜬다).
- 데이터 루트: lifespan 이 만드는 저장소가 리포의 fms_server/maps 에 쌓이지 않게 임시 폴더로.
"""

from __future__ import annotations

import os
import tempfile

os.environ.setdefault("FMS_MQTT_PORT", "18859")
os.environ.setdefault("FMS_DATA_ROOT", tempfile.mkdtemp(prefix="fms_test_"))
# 연결 끊김을 바로 장애로 확정한다 (운영 기본 1.5초 유예는 test_qa_hardening 이 따로 본다)
os.environ.setdefault("FMS_LOST_CONFIRM_S", "0")
os.environ.setdefault("FMS_FLEET_EVENT_THREAD", "0")   # 로봇 보고를 리스너에서 바로 처리 (보고 직후 결과를 본다)

# macOS: torch 와 lightgbm 이 각자 libomp 를 싣는다. torch 가 먼저 올라온 뒤 lightgbm 이 학습하면
# OpenMP 충돌로 segfault 가 난다 (test_ai_anomaly_lstm → test_ai_training_pipeline 순서).
# lightgbm 을 먼저 import 해 두면 같은 프로세스에서 둘 다 돈다. 설치돼 있지 않으면 건너뛴다.
try:
    import lightgbm  # noqa: F401
except ImportError:
    pass
