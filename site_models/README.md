# site_models

`models/` 는 gitignore 라 다른 PC 에서 클론하면 AI 모델이 없다. 에이징 시험에 쓰는 모델만 여기에 둔다.

- `congestion/c2_group_v1`: cleanroom2(`1fc66b00-…`) 혼잡 예측 모델 (LightGBM)
- 실행 환경: `requirements-ai.txt` (모델을 저장한 버전과 맞춘다)
- 에이징 시험은 `AMR-simulator/experiments/aging/aging_c2.py --repo-data` 가 이 폴더를 결과 폴더로 복사해 쓴다.
- 평소 FMS 에서 쓰려면 FMS 를 끈 상태로 `congestion/c2_group_v1` 을 `models/congestion/` 에 복사한다. FMS 는 활성 파일(`active.json`)을 고치므로 `FMS_AI_DIR` 로 이 폴더를 직접 가리키지 않는다.
