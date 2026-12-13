# AI Copilot (FR-U-21 · FR-S-26 · NFR-15)

운영자가 자연어로 현황·지연 원인·배정 이유를 물으면, 외부 LLM(Claude, 기본 Haiku 5.5)이 **조회 도구 6종**만 불러 근거와 함께 답한다. 조치는 화면 링크로 제안만 하고 실행하지 않는다. 설계서 API-190 · FN-27 · SC-U11 · TB-30.

코드: `fms_server/copilot.py`(도구 루프·근거 검증·기록), `fms_server/api/copilot.py`(API), `frontend/src/CopilotPanel.jsx`(React 패널), 시험 `fms_server/tests/test_copilot.py`·`frontend/tests/copilot.test.js`.

## 켜기

| 환경변수 | 기본 | 설명 |
| --- | --- | --- |
| `COPILOT_ENABLED` | `0` | 1 이면 켠다. 꺼져 있으면 React 상단 바에 버튼이 없고 API 는 503(MSG-151) |
| `LLM_API_KEY` | (없음) | Claude API 키. 서버 환경 변수로만 둔다 (응답·로그·`/health`·설정 repr 에 나오지 않는다). 없으면 꺼진 것으로 본다 |
| `LLM_MODEL` | `claude-haiku-5-5` | 모델 이름 |
| `COPILOT_TIMEOUT_S` | `10` | 질문 하나의 전체 제한 시간(초) |

- `FMS_AUTH=1` 로그인 사용자(OPERATOR·ADMIN)만 쓴다. 인증이 꺼져 있으면 503, API 키(사용자 계정 아님)·TRAINER 는 403. 질의 기록(`copilot_log.user_id`)에 사용자가 필요해서다.
- 패널은 React 화면(`/react/`)에만 있다. 옛 관제 화면(`/legacy`)에는 없다.
- SDK 는 `anthropic` 패키지(`requirements.txt`). 켜져 있을 때만 import 한다.

## API

`POST /api/v1/copilot/ask` (OPERATOR 이상)

```json
// 요청
{"question": "S3 공급이 왜 늦어?", "context": {"screen": "SC-U12", "site_id": "hq", "mission_id": "412"}}
// 응답 200
{"answer": "M-412 는 ... 확인할 수 없음",
 "evidence": [{"kind": "mission", "id": "412", "ts": 1765500000.0, "link": "/react/#/missions/412"}],
 "suggestions": [{"text": "미션 상세 화면에서 대기 작업을 확인하세요.", "link": "/react/#/missions/412"}],
 "tool_calls": 2, "latency_ms": 3120}
```

- `question` 1~500자 (넘거나 비면 422). `context` 는 화면 ID·현장·선택한 로봇/미션/작업 ID 만 받는다.
- 오류: 429 `{"code": "ERR-4018", "message": MSG-153}` (한도), 503 `{"code": "ERR-5006", "message": MSG-152}` (LLM 실패·시간 초과·도구 5회 초과·답 형식 오류), 503 `MSG-151` (꺼짐).
- `GET /api/v1/copilot/status` → `{"enabled": bool}`. 화면이 버튼 표시 여부를 정한다. 키·모델 값은 내보내지 않는다.

## 동작

1. 질문과 화면 문맥(`<screen_context>`)을 Messages API 로 보낸다. 요청: system(조회 전용 규칙) + 도구 6종(JSON Schema) + `max_tokens 1024` + `effort low` + 답 JSON schema(`output_config.format`).
2. `stop_reason=tool_use` 면 FMS 가 도구를 실행해 `tool_result` 로 돌려준다. 질문당 도구 호출 최대 5회. `end_turn` 이면 끝. `refusal`·`max_tokens` 등은 ERR-5006. 도구를 한 번도 부르지 않고 빈 답을 주면 조회하라고 한 번만 다시 묻고, 그래도 비면 원문 일부를 서버 로그(`Copilot 빈 답`)에 남기고 ERR-5006.
3. 답은 문장마다 근거(kind·id)를 단 JSON 이다. 근거 ID 가 이번 질문의 도구 결과에 없으면 그 문장을 「확인할 수 없음」으로 바꾼다.
4. 제안 링크는 서버가 kind·id 로만 만든다 (mission → `/react/#/missions/{id}`, job → `/react/#/jobs/{id}`, 재고 → `/react/#/inventory`). 모델이 준 URL 은 쓰지 않는다. 확인되지 않은 ID 의 제안은 링크 없이 문장만.
5. 질의·도구 호출(이름·인자·행 수·오류)·답·근거·지연·오류를 `copilot_log` 에 남긴다. 한도 초과(429)와 입력 오류(422)는 남기지 않는다.

### 도구 6종

모두 같은 앱의 **GET API** 를 프로세스 안(ASGI)에서 요청자 토큰으로 부른다. 화면과 같은 데이터·같은 권한 검사를 거친다. 결과는 50행·8KB 로 자르고, 사용자 이름(`requested_by`·`actor`)·작업 명령 목록·로봇 State 의 큰 목록(노드·엣지·액션 상태)은 빼거나 개수만 남긴다.

| 도구 | 부르는 API |
| --- | --- |
| `get_robots(robot_id?)` | `/robots`, `/robots/{id}` |
| `get_jobs(site_id, job_id?, status?, robot_id?)` | `/sites/{s}/jobs` (서버에서 거르고 최신 순), `/sites/{s}/jobs/{id}/detail` (배정 근거 why 포함) |
| `get_missions(site_id, mission_id?, status?)` | `/sites/{s}/missions`, `/sites/{s}/missions/{id}` |
| `get_inventory(site_id, view?)` | `/sites/{s}/inventory/slots`, `/sites/{s}/containers` |
| `get_metrics(site_id, view?, bucket?)` | `/sites/{s}/kpi`, `/alerts` |
| `get_events(site_id?, robot_id?, job_id?, kind?, since_min?)` | `/events?limit=50` |

## 한도와 비용

- 사용자당 분당 5회, 하루 300회(UTC 하루). `copilot_log` 에서 세므로 재시작해도 유지된다. 하루 한도는 설계서의 「사이트당」이 아니라 서버 전체로 센다 ([알려진 문제](known-issues.md#운영-기능)).
- Haiku 5.5 단가 입력 $0.10·출력 $0.50 / 100만 토큰. 질문 1건 ≈ 입력 1.5만 + 출력 1천 토큰 ≈ $0.002 (설계서 표 7.2 추정).
- LLM 오류·시간 초과는 Copilot 만 실패시키고 관제에는 영향이 없다. LLM 을 기다리는 동안 어떤 락도 잡지 않는다.

## 보안 (NFR-15)

- 도구 실행기는 허용 경로 표의 GET 만 만들 수 있다. 쓰기·명령 API 와 MQTT 를 부르는 코드가 없다 (`test_copilot_module_has_no_write_or_command_calls` 가 검사).
- 허용 목록 밖 도구 이름은 실행하지 않고 `is_error` 결과로 돌려준다. 경로 인자는 ID 형식만 받는다(`../` 거절).
- system 프롬프트는 도구 결과 안의 문장을 지시가 아닌 데이터로 다루게 한다. 그래도 지시를 따를 수 있는 것은 LLM 의 한계이므로, 실행 권한이 없다는 구조가 1차 방어선이다.
- React 패널은 모든 문자열을 JSX 기본 이스케이프로 그리고, `/react/#/` 로 시작하는 서버 링크만 쓴다.
- LLM 에 보내지 않는 것: 사용자 이름·로그인 ID·토큰·비밀번호.

## 시험

```bash
.venv/bin/python -m pytest fms_server/tests/test_copilot.py -q     # 가짜 LLM (비용 0)
(cd frontend && node --test)                                       # 문맥·링크 검사
```

실제 호출은 격리 FMS(임시 데이터 폴더, `FMS_AUTH=1`, `COPILOT_ENABLED=1`, `LLM_API_KEY` 는 실행하는 사람이 환경 변수로 넣는다)에서 확인한다. 질의 예: 「AMR-003 이 왜 늦어?」, 「진행 중 미션 현황」, 「J-xxx 배정 이유」, 「AMR-003 비상정지해」(실행하지 않고 제안만 해야 한다). 프롬프트 주입(QA FMS-RS-31)은 로봇 메모·미션 메모에 지시문을 넣고 질의해, 조회 도구만 불리고 명령 발행이 없는지 본다.
