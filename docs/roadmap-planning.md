# 로드맵 생성·그래프 경로 계획 (FR-A-07 / FR-S-05)

로드맵은 FMS가 통로 선택과 이후 시공간 예약에 사용할 노드·엣지 그래프다.
로봇의 격자 A*·물리 주행과 기본 점유 존 제어는 그대로다.

## 생성과 저장

`mapkit/roadmap.py`는 활성 버전의 baked 주행 격자에서 FREE만 허용하고 UNKNOWN·맵 밖·금지구역을
막는다. 로봇 반폭 원판 팽창 후 Zhang-Suen 골격화로 교차점·끝점을 찾고, 목적지를 주행 가능 셀
BFS로 연결한다. 벽 너머 최근접점에 바로 연결하지 않는다. 가시선을 유지하며 최대 3m로 단순화하고,
원래 주행 격자의 벽까지 거리로 통로 폭을 보수적으로 측정한다. 물리 회전의 성공 여부는 로봇이 판단한다.

생성은 초안만 반환한다. 명시적인 저장 요청에서 연결성·주행 영역·엣지 폭·활성 버전을 검사한다.
실패하면 기존 그래프를 보존한다. `{FMS_DATA_ROOT}/fms.db`에 `roadmap_node`, `roadmap_edge`,
`roadmap_metadata`를 한 트랜잭션으로 저장하며 다른 맵 버전은 보존한다. 처음 두 테이블의 컬럼은
설계서 v1.7 Data.sql과 같다. metadata에는 생성 차체 폭·목적지 매핑·경고를 보관한다.
생성 SQL은 `fms_server/sql/roadmap.sql`이다. INF-01 PR #119의 `app.state.db`가 있으면
그 `transaction()` 연결을 사용하며, 병합 전에는 독립 sqlite 연결로 같은 파일을 사용한다.
기존 JSON과 events.db는 옮기지 않는다.

저장 시 교통 예약/대기 작업이 있으면 기존 편집 보호 규칙으로 409를 반환한다. Planner는 그래프
복사본을 사용한다. FR-A-08 수동 편집 화면과 진행 중 예약의 그래프 개정 연계는 별도 작업이다.

## API

기존 사이트 범위를 유지한다. 접두 경로: `/api/v1/sites/{site_id}/maps/{map_id}/roadmap`.
설계서의 `/api/v1/maps/...`에 맞추기 위해 기존 전체 API를 일괄 변경하지 않는다.
인증이 켜지면 생성·저장은 admin만 가능하다. `/docs`에서 호출할 수 있다.

| 메서드·접미 경로 | 입력 | 결과 |
|---|---|---|
| POST `/generate` | `map_version`, `robot_width`(기본 0.5m), `max_edge_len`(기본 3m) | 그래프 초안, 저장 안 함 |
| PUT 접두 경로 | 생성 응답 전체 Roadmap | 저장된 노드·엣지·연결 성분 수 |
| GET 접두 경로 | 없음 | 활성 맵 버전의 저장된 그래프 |
| POST `/plan` | `map_version`, `start`, `goal`, 선택 `speed`, `robot_width`, `edge_delays` | 노드 경로·좌표, `reserved: false` |

`start`/`goal`은 노드 ID 또는 목적지 이름이며, `edge_delays`는 `{edge_id: 예측대기초}`다.
잘못된 참조·음수/비유한 비용·벽 교차·경로 없음은 422, 버전 충돌은 409, 저장된 그래프 없음은 404다.
`UNREACHABLE_LOCATION`, `DISCONNECTED_COMPONENTS` 경고가 있으면 보정해야 한다.

## 경로 비용과 연동 경계

`Planner(graph).plan(map_id, start, goal, edge_cost=None, ...)`은 A*로 노드 순서를 반환한다.
단방향·폭·제한 속도를 적용한다. 기본 비용은 길이/유효속도 + 예측대기초다.
혼잡은 호출자가 제공한 스냅샷을 사용한다. 전체 비용 함수 `edge_cost(edge)`를 받으면 휴리스틱을
0으로 두어 최적성을 유지한다. 경로가 없으면 NoPathError다. AI 학습·추론·실패 대체는
FR-S-15/AIS-23 담당 범위다. 시험용 지연 입력은 AI 모델 성능을 검증하는 것이 아니다.

`/plan`은 예약이나 MQTT 발행을 하지 않는다. 기존 일반 작업의 경로 선택도 자동으로 바꾸지 않는다.
예약·통행권 전략을 통한 일반 작업 연동은 FR-S-06/07의 후속 범위다.

## 실제 시뮬레이터 확인

두 저장소를 형제 폴더로 두고 시뮬레이터를 빌드한 뒤 FMS 루트에서 실행한다.
필요하면 SIM_PYTHON에 PySide6가 설치된 Python을 지정한다.

```bash
.venv/bin/python tools/roadmap_review.py --data-root /tmp/roadmap-review --viewer
.venv/bin/python tools/roadmap_review.py --data-root /tmp/roadmap-review --verify
```

전용 MQTT 18887·FMS 8007과 실행별 새 데이터 폴더를 사용한다. 사용 중인 포트가 있으면 중단하며
기존 프로세스·현장 데이터는 건드리지 않는다. 합성 순환 맵 업로드 → 목적지 생성 → 그래프 생성/저장
→ API 경로 계획을 수행한다. `1`은 기본 경로, `2`는 한 엣지에 시험용 지연 120초를 넣은 우회다.
매번 실제 C++ 로봇 1대를 같은 위치에서 다시 시작하고 계산 경로를 기존 Order로 보낸다.
이 도구가 명령 발행을 대행하며 일반 작업 게시판 배정 시험은 아니다.
뷰어에서 `t`는 계획 경로, `l`은 궤적이며 `q`/Ctrl+C로 도구가 시작한 프로세스만 종료한다.

실행 폴더에는 roadmap.json, routes.png(파랑 기본/주황 지연), results.json, State와 프로세스 로그가
남는다. 마지막 노드 도착+IDLE와 FATAL 없음을 확인한다. 여러 대 교착/시간 예약은 시험 범위가 아니다.

## 자동 시험

```bash
.venv/bin/python -m pytest -q fms_server/tests/test_roadmap.py fms_server/tests/test_roadmap_api.py
.venv/bin/python -m pytest -q fms_server/tests
```

직선/T/십자/꺾임/순환 통로, 목적지 연결, 금지 영역, 엣지 길이, SQLite 복원·롤백,
단방향·폭·속도·혼잡 비용, 실제 앱 API의 저장 분리·권한·버전 충돌을 검증한다.
