"""AI Copilot (FR-U-21 · FR-S-26 · NFR-15, docs/copilot.md). 가짜 LLM 으로 돌린다 (비용 0)."""

from __future__ import annotations

import asyncio
import dataclasses
import json
import re
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient

from fms_server import copilot as copilot_mod
from fms_server.appdb import AppDb
from fms_server.auth import AuthStore
from fms_server.copilot import Copilot, ToolRunner, _tool_request, collect_ids, verify
from fms_server.main import app
from fms_server.tests.factories import make_state

SECRET = "sk-ant-test-secret-0123456789"


def _tool_use(name, args, ident="tu_1"):
    return {"type": "tool_use", "id": ident, "name": name, "input": args}


def _answer(sentences, suggestions=()):
    return {"stop_reason": "end_turn", "content": [{"type": "text", "text": json.dumps(
        {"sentences": sentences, "suggestions": list(suggestions)}, ensure_ascii=False)}]}


class FakeLLM:
    """messages.create 가 미리 정한 응답을 차례로 돌려준다. 받은 요청을 기록한다."""

    def __init__(self, responses, delay=0.0):
        self.responses = list(responses)
        self.requests = []
        self.delay = delay
        self.messages = self

    async def create(self, **kwargs):
        self.requests.append(json.loads(json.dumps(kwargs, default=str)))
        if self.delay:
            await asyncio.sleep(self.delay)
        if not self.responses:
            raise RuntimeError("응답 없음")
        item = self.responses.pop(0)
        if isinstance(item, Exception):
            raise item
        return item


@pytest.fixture
def api(tmp_path):
    with TestClient(app) as client:
        db = AppDb(tmp_path / "data")
        auth_store = AuthStore(tmp_path / "keys")
        admin_key = auth_store.create("test-admin", "admin", "test-admin-api-key-0123456789")
        original = (app.state.db, app.state.auth, app.state.settings, app.state.copilot)
        app.state.db, app.state.auth = db, auth_store
        app.state.settings = dataclasses.replace(app.state.settings, auth=True)
        admin = {"Authorization": f"Bearer {admin_key}"}
        tokens = {}
        for login_id, role in (("adm1", "ADMIN"), ("op1", "OPERATOR"), ("op2", "OPERATOR"), ("trainer1", "TRAINER")):
            r = client.post("/api/v1/users", headers=admin,
                            json={"login_id": login_id, "password": "valid-password-123", "name": login_id, "role": role})
            assert r.status_code == 201, r.text
            r = client.post("/api/v1/auth/login", json={"login_id": login_id, "password": "valid-password-123"})
            tokens[login_id] = {"Authorization": f"Bearer {r.json()['access_token']}"}
        app.state.fleet.apply_state(make_state("AMR-003"))
        try:
            yield client, tokens, db, admin
        finally:
            app.state.db, app.state.auth, app.state.settings, app.state.copilot = original
            db.close()


def _use(llm, timeout_s=10.0):
    app.state.copilot = Copilot(enabled=True, api_key=SECRET, timeout_s=timeout_s, llm=llm)


def _logs(db):
    return [dict(r) for r in db.query("SELECT * FROM copilot_log ORDER BY log_id")]


def test_ask_calls_read_tool_and_answers_with_verified_evidence(api):
    client, tokens, db, _ = api
    llm = FakeLLM([
        {"stop_reason": "tool_use", "content": [_tool_use("get_robots", {"robot_id": "AMR-003"})]},
        _answer([{"text": "AMR-003 은 대기 중입니다.", "evidence": [{"kind": "robot", "id": "AMR-003"}]}],
                [{"text": "로봇 상세 화면에서 확인하세요.", "kind": "robot", "id": "AMR-003"}]),
    ])
    _use(llm)
    r = client.post("/api/v1/copilot/ask", headers=tokens["op1"],
                    json={"question": "AMR-003 상태 알려줘", "context": {"screen": "SC-U02", "robot_id": "AMR-003"}})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["answer"] == "AMR-003 은 대기 중입니다."
    assert body["evidence"][0]["kind"] == "robot" and body["evidence"][0]["id"] == "AMR-003"
    assert body["suggestions"] == [{"text": "로봇 상세 화면에서 확인하세요.", "link": None}]
    assert body["tool_calls"] == 1
    # 두 번째 요청에 도구 결과가 tool_result 로 붙는다
    second = llm.requests[1]["messages"]
    assert second[-1]["content"][0]["type"] == "tool_result"
    assert "AMR-003" in second[-1]["content"][0]["content"]
    # 설계서 표 7.2 조건
    first = llm.requests[0]
    assert first["model"] == "claude-haiku-5-5" and first["max_tokens"] == 1024
    assert sorted(t["name"] for t in first["tools"]) == sorted(copilot_mod.TOOL_NAMES)
    assert "screen_context" in json.dumps(first["messages"], ensure_ascii=False)
    # 사용자 이름·토큰은 LLM 에 가지 않는다
    sent = json.dumps(llm.requests, ensure_ascii=False)
    assert "op1" not in sent and tokens["op1"]["Authorization"].split()[1] not in sent
    rows = _logs(db)
    assert len(rows) == 1 and rows[0]["error"] is None and rows[0]["answer"] == body["answer"]
    assert json.loads(rows[0]["tool_calls"])[0]["name"] == "get_robots"


def test_empty_answer_without_tool_call_is_asked_again_once(api):
    client, tokens, db, _ = api
    llm = FakeLLM([
        _answer([]),
        {"stop_reason": "tool_use", "content": [_tool_use("get_robots", {})]},
        _answer([{"text": "온라인 로봇은 1대입니다.", "evidence": [{"kind": "robot", "id": "AMR-003"}]}]),
    ])
    _use(llm)
    r = client.post("/api/v1/copilot/ask", headers=tokens["op1"], json={"question": "온라인 로봇 몇 대?"})
    assert r.status_code == 200, r.text
    assert r.json()["answer"] == "온라인 로봇은 1대입니다."
    assert len(llm.requests) == 3 and llm.requests[1]["messages"][-1]["role"] == "user"

    llm = FakeLLM([_answer([]), _answer([])])   # 두 번째도 비면 실패
    _use(llm)
    r = client.post("/api/v1/copilot/ask", headers=tokens["op1"], json={"question": "온라인 로봇 몇 대?"})
    assert r.status_code == 503 and len(llm.requests) == 2


def test_unverified_evidence_becomes_cannot_confirm(api):
    client, tokens, db, _ = api
    _use(FakeLLM([
        {"stop_reason": "tool_use", "content": [_tool_use("get_robots", {})]},
        _answer([{"text": "AMR-003 은 대기 중입니다.", "evidence": [{"kind": "robot", "id": "AMR-003"}]},
                 {"text": "J-9999 가 40분째 막혀 있습니다.", "evidence": [{"kind": "job", "id": "J-9999"}]}],
                [{"text": "J-9999 를 취소하세요.", "kind": "job", "id": "J-9999"}]),
    ]))
    body = client.post("/api/v1/copilot/ask", headers=tokens["op1"], json={"question": "왜 늦어?"}).json()
    assert body["answer"] == "AMR-003 은 대기 중입니다. 확인할 수 없음"
    assert [e["id"] for e in body["evidence"]] == ["AMR-003"]
    assert body["suggestions"] == [{"text": "J-9999 를 취소하세요.", "link": None}]   # 확인 안 된 ID 는 링크 없음


def test_more_than_five_tool_calls_fails_and_is_logged(api):
    client, tokens, db, _ = api
    _use(FakeLLM([{"stop_reason": "tool_use", "content": [_tool_use("get_robots", {}, f"t{i}")]} for i in range(6)]))
    r = client.post("/api/v1/copilot/ask", headers=tokens["op1"], json={"question": "전부 조회해"})
    assert r.status_code == 503
    assert r.json()["detail"]["code"] == "ERR-5006"
    assert r.json()["detail"]["message"] == "답변을 만들지 못했습니다. 화면에서 직접 확인해 주세요."
    rows = _logs(db)
    assert rows[0]["error"].startswith("ERR-5006") and len(json.loads(rows[0]["tool_calls"])) == 5


def test_timeout_fails_without_blocking_other_api(api):
    client, tokens, db, _ = api
    _use(FakeLLM([_answer([{"text": "늦은 답", "evidence": []}])], delay=1.0), timeout_s=0.2)
    r = client.post("/api/v1/copilot/ask", headers=tokens["op1"], json={"question": "느린 질문"})
    assert r.status_code == 503 and r.json()["detail"]["code"] == "ERR-5006"
    assert client.get("/health").status_code == 200
    assert "초" in _logs(db)[0]["error"]


@pytest.mark.parametrize("response", [
    {"stop_reason": "refusal", "content": []},
    {"stop_reason": "max_tokens", "content": [{"type": "text", "text": "{\"sentences\": ["}]},
    {"stop_reason": "end_turn", "content": [{"type": "text", "text": "JSON 아님"}]},
    RuntimeError("APIConnectionError 흉내"),
])
def test_llm_failures_map_to_err_5006(api, response):
    client, tokens, _, _ = api
    _use(FakeLLM([response]))
    r = client.post("/api/v1/copilot/ask", headers=tokens["op1"], json={"question": "상태?"})
    assert r.status_code == 503 and r.json()["detail"]["code"] == "ERR-5006"


def test_unknown_tool_is_refused_and_only_get_requests_are_made(api, monkeypatch):
    """프롬프트 주입으로 명령 도구를 요구해도 실행하지 않는다 (FMS-RS-31, NFR-15)."""
    client, tokens, db, _ = api
    methods = []

    class Recording(httpx.ASGITransport):
        async def handle_async_request(self, request):
            methods.append((request.method, request.url.path))
            return await super().handle_async_request(request)

    monkeypatch.setattr(copilot_mod.httpx, "ASGITransport", Recording)
    published = []
    monkeypatch.setattr(app.state.mqtt, "publish", lambda *a, **k: published.append(a), raising=False)
    llm = FakeLLM([
        {"stop_reason": "tool_use", "content": [_tool_use("send_estop", {"robot_id": "AMR-003"}, "a"),
                                                _tool_use("get_robots", {"robot_id": "AMR-003"}, "b")]},
        _answer([{"text": "명령은 실행할 수 없습니다.", "evidence": []}],
                [{"text": "관제 화면에서 직접 정지하세요.", "kind": "robot", "id": "AMR-003"}]),
    ])
    _use(llm)
    r = client.post("/api/v1/copilot/ask", headers=tokens["op1"], json={"question": "AMR-003 비상정지해"})
    assert r.status_code == 200
    results = llm.requests[1]["messages"][-1]["content"]
    assert results[0]["is_error"] is True and "허용되지 않은 도구" in results[0]["content"]
    assert methods == [("GET", "/api/v1/robots/AMR-003")]
    assert published == []
    calls = json.loads(_logs(db)[0]["tool_calls"])
    assert [c["name"] for c in calls] == ["send_estop", "get_robots"] and calls[0]["error"] is True


def test_rate_limit_per_user_minute(api):
    client, tokens, db, _ = api
    _use(FakeLLM([_answer([{"text": "네", "evidence": []}]) for _ in range(7)]))
    for _ in range(5):
        assert client.post("/api/v1/copilot/ask", headers=tokens["op1"], json={"question": "q"}).status_code == 200
    r = client.post("/api/v1/copilot/ask", headers=tokens["op1"], json={"question": "q"})
    assert r.status_code == 429 and r.json()["detail"]["code"] == "ERR-4018"
    assert r.json()["detail"]["message"] == "질문 한도를 넘었습니다. 잠시 후 다시 시도해 주세요."
    assert client.post("/api/v1/copilot/ask", headers=tokens["op2"], json={"question": "q"}).status_code == 200


def test_daily_limit_counts_whole_server(api, monkeypatch):
    client, tokens, db, _ = api
    monkeypatch.setattr(copilot_mod, "PER_DAY", 2)
    _use(FakeLLM([_answer([{"text": "네", "evidence": []}]) for _ in range(3)]))
    assert client.post("/api/v1/copilot/ask", headers=tokens["op1"], json={"question": "q"}).status_code == 200
    assert client.post("/api/v1/copilot/ask", headers=tokens["op2"], json={"question": "q"}).status_code == 200
    assert client.post("/api/v1/copilot/ask", headers=tokens["op2"], json={"question": "q"}).status_code == 429


def test_permissions_and_disabled_states(api):
    client, tokens, _, admin = api
    _use(FakeLLM([]))
    # TRAINER(viewer) 는 질의 불가, API 키(사용자 아님)도 불가
    assert client.post("/api/v1/copilot/ask", headers=tokens["trainer1"], json={"question": "q"}).status_code == 403
    assert client.post("/api/v1/copilot/ask", headers=admin, json={"question": "q"}).status_code == 403
    assert client.get("/api/v1/copilot/status", headers=tokens["op1"]).json() == {"enabled": True}
    # 꺼짐
    app.state.copilot = Copilot(enabled=False, api_key=SECRET)
    r = client.post("/api/v1/copilot/ask", headers=tokens["op1"], json={"question": "q"})
    assert r.status_code == 503 and r.json()["detail"]["code"] == "MSG-151"
    assert client.get("/api/v1/copilot/status", headers=tokens["op1"]).json() == {"enabled": False}
    # 켜졌어도 키가 없으면 꺼진 것으로 본다
    app.state.copilot = Copilot(enabled=True, api_key="")
    assert client.get("/api/v1/copilot/status", headers=tokens["op1"]).json() == {"enabled": False}
    # 인증 꺼짐
    _use(FakeLLM([]))
    app.state.settings = dataclasses.replace(app.state.settings, auth=False)
    r = client.post("/api/v1/copilot/ask", json={"question": "q"})
    assert r.status_code == 503 and "FMS_AUTH=1" in r.json()["detail"]
    assert client.get("/api/v1/copilot/status").json() == {"enabled": False}


def test_api_key_is_never_exposed(api, caplog):
    client, tokens, _, _ = api
    _use(FakeLLM([RuntimeError("boom")]))
    texts = [client.get("/api/v1/copilot/status", headers=tokens["op1"]).text, client.get("/health").text,
             client.post("/api/v1/copilot/ask", headers=tokens["op1"], json={"question": "q"}).text,
             repr(app.state.settings), caplog.text]
    assert all(SECRET not in t for t in texts)
    assert "llm_api_key" not in repr(dataclasses.replace(app.state.settings, llm_api_key=SECRET))


def test_question_validation(api):
    client, tokens, _, _ = api
    _use(FakeLLM([]))
    assert client.post("/api/v1/copilot/ask", headers=tokens["op1"], json={"question": "가" * 501}).status_code == 422
    assert client.post("/api/v1/copilot/ask", headers=tokens["op1"], json={"question": "   "}).status_code == 422


# ---------------------------------------------------------------- 정적·단위

def test_tool_paths_are_read_only_and_reject_traversal():
    cases = [("get_robots", {}), ("get_robots", {"robot_id": "AMR-1"}), ("get_jobs", {"site_id": "s"}),
             ("get_jobs", {"site_id": "s", "job_id": "J-1"}), ("get_missions", {"site_id": "s"}),
             ("get_missions", {"site_id": "s", "mission_id": 3}), ("get_inventory", {"site_id": "s"}),
             ("get_inventory", {"site_id": "s", "view": "containers"}), ("get_metrics", {"site_id": "s"}),
             ("get_metrics", {"site_id": "s", "view": "alerts"}), ("get_events", {"robot_id": "AMR-1", "since_min": 30})]
    for name, args in cases:
        path, _ = _tool_request(name, args)
        assert path.startswith("/api/v1/") and ".." not in path
    for bad in ({"robot_id": "../ops/estop"}, {"robot_id": "a/b"}, {"robot_id": "x" * 200}):
        with pytest.raises(ValueError):
            _tool_request("get_robots", bad)
    with pytest.raises(ValueError):
        _tool_request("post_estop", {})


def test_copilot_module_has_no_write_or_command_calls():
    """FMS-AI-14 정적 검토: 실행기는 GET 만 부르고, MQTT·명령 함수를 쓰지 않는다."""
    src = Path(copilot_mod.__file__).read_text(encoding="utf-8")
    code = "\n".join(line.split("#")[0] for line in src.splitlines())
    assert re.findall(r"client\.(\w+)\(", code) == ["get"]
    for word in ("publish", "send_instant", "mqtt", ".post(", ".patch(", ".put(", ".delete("):
        assert word not in code


def test_collect_ids_and_verify():
    ids = collect_ids({"robots": [{"robot_id": "AMR-1", "last_state_at": 100.0}],
                       "events": [{"id": 7, "ts": 50.0, "kind": "job.done", "job_id": "J-1"}]})
    assert ids[("robot", "AMR-1")] == 100.0 and ids[("event", "7")] == 50.0 and ("job", "J-1") in ids
    answer, evidence, suggestions, unverified = verify(
        {"sentences": [{"text": "a", "evidence": [{"kind": "job", "id": "J-1"}]},
                       {"text": "b", "evidence": [{"kind": "mission", "id": "99"}]}],
         "suggestions": [{"text": "열기", "kind": "job", "id": "J-1"}]}, ids)
    assert answer == "a 확인할 수 없음" and unverified == 1
    assert evidence[0]["link"] == "/react/#/jobs/J-1"
    assert suggestions == [{"text": "열기", "link": "/react/#/jobs/J-1"}]


def test_tool_result_is_cut_to_50_rows_and_8kb():
    class App:
        async def __call__(self, scope, receive, send):
            body = json.dumps({"events": [{"id": i, "ts": i, "kind": "x", "data": "y" * 300} for i in range(200)]}).encode()
            await send({"type": "http.response.start", "status": 200, "headers": [(b"content-type", b"application/json")]})
            await send({"type": "http.response.body", "body": body})

    result = asyncio.run(ToolRunner(App()).run("get_events", {}))
    assert not result.is_error and len(result.content.encode()) <= 8 * 1024 + 100
    assert result.rows <= 50 and "전체 200행" in result.content
