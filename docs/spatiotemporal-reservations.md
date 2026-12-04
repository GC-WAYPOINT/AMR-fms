# 시공간 예약 (FR-S-06, #57)

[FMS 사용법](../fms_server/README.md) · [로드맵](roadmap-planning.md) · [기존 점유 존](traffic.md)

기준은 design-doc `설계서/설계서_v1.10.html`의 FR-S-06, FN-04, API-075, L-05다.
노드·엣지별 예상 사용 시간창을 메모리에 예약하며, 기존 ZONE을 기본값으로 유지한다.
예약 테이블은 설계서 추적성 표의 `메모리, L-05`를 따른다. 공용 Data.sql·MQTT 계약은 변경하지 않는다.

## 시간창 계산

- 엣지 이동 시간은 `length / min(로봇 최고 속도, 엣지 제한 속도)`다.
- 노드 체류에는 방향 전환과 명령에 지정된 action duration을 더한다. 회전 예측 속도는 기본 1 rad/s다.
- 앞뒤 여유는 `로봇 길이 / 속도 + safety_margin_sec`이며 기본 추가 여유는 0.5초다.
- 시간창은 epoch 초의 `[enter, exit)`다. 같은 자원의 창이 겹치면 전체 출발 시각을 늦춰 충돌 없는 창을 찾는다.
- 노드 capacity를 반영한다. 같은 끝점을 갖는 반대 방향 엣지 ID도 같은 물리 자원으로 처리한다.
- 연결된 single_occupancy 통로는 진입~이탈 동안 통로의 모든 엣지를 한 번에 예약한다.
- 계산과 저장은 원자적이다. 대기 한도를 넘거나 잘못된 경로이면 일부 예약을 남기지 않는다.

시간창은 예측이다. **시간이 지났다는 이유만으로 실제 사용권을 해제하지 않는다.**
action duration이 없는 동작이나 실제 지연 때문에 예측보다 늦을 수 있다. 지연 창 재계산은 #59다.

## 초기 전략의 실제 허가

#57은 출발 위치에서 기다리고 **전체 경로의 사용권을 확보한 뒤 출발**하는 보수적인 전략이다.
다음 2~3노드만 확보하면서 진행하는 rolling 통행권은 #58에서 추가한다.

- 같은 맵에서 다른 로봇이 사용권을 가진 물리 경로와 겹치면 예측 종료 시각과 관계없이 대기한다.
- 새 위치를 확인할 수 없거나 다른 로봇의 차체가 경로에 있으면 출발하지 않는다.
- 기존 점유 존 gate·맵 이동 정원도 계속 적용한다. gate가 추가한 연결 구간도 보호 경로에 포함한다.
- 실제 허가 의도를 기존 작업 JSON 스냅샷에 먼저 저장한 뒤 MQTT 오더를 발행한다.
- 발행 성공 여부가 불명확하거나 취소·통신 두절·오류가 발생해도 사용권을 유지한다.
- 종료 작업의 새 State가 같은 맵/버전, 무오더, 정지 상태임을 확인한 뒤 사용권을 해제한다.
  그 자리에 남은 로봇의 차체는 다음 작업의 출발 검사에서 계속 고려한다.
- 서버 재시작 때 미해제 사용권을 기존 작업 스냅샷에서 복원한다. 복원 오류이면 새 출발을 보류한다.

RESERVATION은 예약 경계의 그래프 노드를 생략하지 않는다. 따라서 ZONE의 직선 중간점 축소보다
중간 정지가 많을 수 있다. 현재 단일 맵의 이동·대기·적재·하차 작업을 지원한다. 다층 이동과 고정
직선 도킹·주차 동작은 ZONE을 사용한다. 이 제한과 단일 사용권을 단계적으로 개선하는 작업은 별도다.
공식 로봇의 노드 사이 경로 계획·동적 장애물 회피는 그대로이며, 모든 환경의 충돌 안전을 입증한 시험은 아니다.

## 설정과 API

맵 범위 설정은 기존 `traffic.json`의 options에 저장한다. 상위 정책 API의 `strategy_config` 적용은
해당 정책 기능과 연결할 후속 접점이며, 이 작업에서 정책 테이블이나 다른 담당자의 정책 API는 수정하지 않는다.

먼저 로드맵을 생성·저장하고 `use_for_jobs=true`로 전환한다. 모든 작업과 실제 사용권을 종료한 뒤
기존 교통 설정 API로 전환한다. 인증이 켜져 있으면 전략/안전 여유 설정은 admin만 가능하다.

```text
PUT /api/v1/sites/{site_id}/maps/{map_id}/traffic
{"traffic_control":"RESERVATION","safety_margin_sec":0.5}

PUT /api/v1/sites/{site_id}/maps/{map_id}/traffic
{"traffic_control":"ZONE"}
```

전략만 설정할 때 기존 맵 정원은 보존한다. 실행 중 작업·미해제 사용권이 있으면 409다.
RESERVATION 상태에서 로드맵 적용을 끄거나 비활성 그래프로 교체하려면 먼저 ZONE으로 전환한다.
새 프레임워크·DB·로봇 스키마 변경은 없다. 기존 웹 설정 화면은 수정하지 않았으며 `/docs`에서 호출한다.

| 조회 | 설명 |
| --- | --- |
| GET `/api/v1/traffic/reservations?map_id=...&horizon_s=30` | API-075. 전역 UUID로 맵 선택 |
| GET `/api/v1/sites/{site_id}/maps/{map_id}/traffic/reservations?horizon_s=30` | 기존 FMS의 현장 범위 경로 |

둘 다 조회만 하며 예약·발행하지 않는다. horizon_s는 0 초과~3600초다. 옛 맵 ID가 여러 현장에 중복되면
전역 경로는 409를 반환하므로 현장 범위 경로를 사용한다.

응답의 items에는 resource, kind(NODE/EDGE), robot_id, job_id, map_version, enter/exit와 예상 시각이 있다.
`admitted`는 전체 경로 사용권 확보 여부다. 현재 `released`는 기존 gate까지 포함한 오더 전체가 허가된
경우 true다. 부분 gate 허가는 기존 오더의 노드별 released를 확인한다. `overdue`인 미해제 자원도 숨기지 않는다.
오더의 기존 reserved_window는 대응하는 노드의 참고 창이며 로봇의 시간 기반 제어 명령이 아니다.

## 관측 기록과 검증

기존 allocator/State 처리 경로에서 최대 1초 간격으로 활성 자원 스냅샷을
`{FMS_DATA_ROOT}/records/reservations.jsonl`에 기록한다. ts·자원·로봇·진입/이탈·사용권을 남기며
실험 러너는 이를 실행별 L-05 파일로 수집할 수 있다. 새 스레드는 만들지 않는다.

```bash
.venv/bin/python -m pytest -q fms_server/tests/test_reservations.py fms_server/tests/test_reservation_strategy.py
.venv/bin/python -m pytest -q fms_server/tests
```

단위 시험은 시간 중복·용량·단일 점유 통로·역방향 엣지·동시 예약·실패 원자성을 확인한다.
실제 앱 통합 시험은 기존 작업 배정, 시각 경과만으로 출발하지 않음, 실제 완료 뒤 출발, 불확실한
발행·취소·오래된 보고·다른 맵 보고의 사용권 유지, 재시작 복원, gate 우회 구간, API 권한을 확인한다.
실주행은 공식 AMR-simulator 원본과 공식 맵에서 별도로 확인하고 사용 버전·작업 ID·결과를 기록한다.
