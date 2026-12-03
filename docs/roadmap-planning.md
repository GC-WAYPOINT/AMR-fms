# 로드맵 생성·그래프 경로 계획 (FR-A-07 / FR-S-05)

로드맵은 FMS가 통로 선택과 이후 시공간 예약에 사용할 노드·엣지 그래프다.
로봇의 격자 A*·물리 주행과 기본 점유 존 제어는 그대로다.

## 생성과 저장

`mapkit/roadmap.py`는 활성 버전의 baked 주행 격자에서 FREE만 허용하고 UNKNOWN·맵 밖·금지구역을
막는다. 로봇 반폭 원판 팽창 후 Zhang-Suen 골격화로 교차점·끝점을 찾고, 목적지를 가시선 또는
주행 가능 셀 BFS로 연결한다. 벽 너머 최근접점에 바로 연결하지 않는다. 가시선을 유지하며 최대 3m로 단순화하고,
원래 주행 격자의 벽까지 거리로 통로 폭을 보수적으로 측정한다. 물리 회전의 성공 여부는 로봇이 판단한다.
큰 공식 맵은 약 0.1m의 보수적 격자에서 골격화한 뒤 모든 연결을 원래 해상도에서 검사한다.
거리 변환은 벡터화하며, 불변 이미지와 차체 폭별로 최근 두 개의 주행 격자를 캐시한다.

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
| PUT `/routing` | `map_version`, `use_for_jobs` | 해당 맵에서 다음 작업에 로드맵 경로를 사용할지 전환 |

`start`/`goal`은 노드 ID 또는 목적지 이름이며, `edge_delays`는 `{edge_id: 예측대기초}`다.
잘못된 참조·음수/비유한 비용·벽 교차·경로 없음은 422, 버전 충돌은 409, 저장된 그래프 없음은 404다.
`UNREACHABLE_LOCATION`, `DISCONNECTED_COMPONENTS` 경고가 있으면 보정해야 한다.

## 경로 비용과 연동 경계

`Planner(graph).plan(map_id, start, goal, edge_cost=None, ...)`은 A*로 노드 순서를 반환한다.
단방향·폭·제한 속도를 적용한다. 기본 비용은 길이/유효속도 + 예측대기초다.
혼잡은 호출자가 제공한 스냅샷을 사용한다. 전체 비용 함수 `edge_cost(edge)`를 받으면 휴리스틱을
0으로 두어 최적성을 유지한다. 경로가 없으면 NoPathError다. AI 학습·추론·실패 대체는
FR-S-15/AIS-23 담당 범위다. 시험용 지연 입력은 AI 모델 성능을 검증하는 것이 아니다.

`/plan`은 경로 조회만 한다. 기본 `use_for_jobs=false`이며 기존 동작을 유지한다.
명시적으로 적용하면 `roadmap_jobs.py`가 기존 `TrafficController.prepare()` 안에서 작업 Order에
로드맵 경유점을 추가한다. 이후 기존 점유 존/층 정원 허가를 통과한 Order만 JobCoordinator가 발행한다.
새 경유점은 명령 완료 수에서 제외하고 원래 목적지/액션만 진행률로 센다. 재시작한 작업도 원래 명령
번호 매핑을 보존한다. 실행 중 작업이 있으면 경로 방식을 바꿀 수 없다.
공식 로봇은 Order 노드마다 도착·정지·자세 정렬하므로, 전송 전에 같은 통로의 직선 중간점을 줄인다.
원래 그래프 경로에서 최대 0.15m 이내이며 차체 폭으로 팽창한 격자의 가시선 검사를 통과할 때만
생략한다. 꺾임·되돌아감·원래 목적지·액션·도킹 진입점은 유지한다. 전체 A* 노드 순서는
`job.traffic.roadmap.paths`에 그대로 남기고, 이후 기존 점유 존 gate와 허가를 적용한다.
남는 회전 지점과 최종 목적지는 공식 로봇의 기존 정지 규칙을 따르므로 무정지 주행을 보장하지 않는다.
노드·엣지 시간창 예약과 2~3노드 통행권은 FR-S-06/07의 후속 범위다.
시간창 예약을 연결할 때는 예약·통행권 경계 노드를 전송 생략 대상에서 제외하는 처리가 필요하다.

## 실제 시뮬레이터 확인

두 저장소를 형제 폴더로 두고 시뮬레이터 README대로 빌드한다. AMR-fms를 실행하고,
**AMR-simulator 리포 원본의 공식 런처**에서 브로커·로봇·뷰어를 실행한다.

```bash
# AMR-fms 루트
.venv/bin/uvicorn fms_server.main:app --host 127.0.0.1 --port 8000
# AMR-simulator 루트 (다른 터미널)
./launcher
```

1. 공식 `maps/empty_hall1` 등 저장소에 포함된 맵을 FMS 맵 업로드로 등록한다.
2. 공식 런처에서 같은 맵으로 로봇을 시작하고 FMS에서 현장·맵에 배정한다. 기존 로봇 ID와 중복되지 않게 한다.
3. 웹의 **맵 관리 → 로드맵 생성·저장**에서 차체 폭과 생성 결과를 확인하고 저장한다.
4. **로드맵 경로 전환**에서 작업 적용을 켠다. 꺼져 있으면 기존 경로를 유지한다.
5. 기존 작업 게시판에서 목적지 이동 또는 프리셋을 AMR에 배정한다.
6. 공식 뷰어(`t`: 계획 경로, `l`: 궤적)에서 이동을 보고 게시판의 완료/진행 수를 확인한다.

입증할 것은 공식 로봇의 실제 이동, 원래 명령 수대로 진행률 집계, 작업 성공, 기존 점유 존 허가 유지다.
시뮬레이터 소스와 MQTT 계약은 변경하지 않는다. 별도 시뮬레이터·합성 데모 맵·대체 실행기를 사용하지 않는다.
수동 점검 체크리스트는 [로드맵 로컬 확인](roadmap-validation.md)을 참고한다.

## 자동 시험

```bash
.venv/bin/python -m pytest -q fms_server/tests/test_roadmap.py fms_server/tests/test_roadmap_api.py
.venv/bin/python -m pytest -q fms_server/tests/test_roadmap_jobs.py
.venv/bin/python -m pytest -q fms_server/tests
```

직선/T/십자/꺾임/순환 통로, 목적지 연결, 금지 영역, 엣지 길이, SQLite 복원·롤백,
단방향·폭·속도·혼잡 비용, 실제 앱 API의 저장 분리·권한·버전 충돌을 검증한다.
