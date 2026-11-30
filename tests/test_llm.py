"""agent/llm.py: chuyển định dạng, đọc phản hồi (httpx MockTransport), đếm lượt, cache, dự phòng."""

from __future__ import annotations

import json
from pathlib import Path

import httpx
import pytest

from agent.llm import (
    FOREIGN_SIGNATURE,
    CachedLLM,
    ClaudeLLM,
    FakeLLM,
    FallbackLLM,
    GeminiLLM,
    KeyInvalid,
    LLMResponse,
    OllamaLLM,
    QuotaExceeded,
    ToolCall,
    ToolSpec,
    TrackedLLM,
    Unavailable,
    fallback_chain,
    gemini_keys,
    get_llm,
    pacific_day,
    rate_wait_seconds,
)
from engine.store import LogStore

TOOL = ToolSpec("tim_kiem", "tìm", {"type": "object", "properties": {"query": {"type": "string"}}})
CONVO = [
    {"role": "system", "content": "hệ thống"},
    {"role": "user", "content": "hỏi"},
    {
        "role": "assistant",
        "content": "",
        "tool_calls": [{"id": "c1", "name": "tim_kiem", "args": {"query": "x"}}],
    },
    {"role": "tool", "tool_call_id": "c1", "name": "tim_kiem", "content": '{"so_ket_qua": 1}'},
    {"role": "tool", "tool_call_id": "c2", "name": "tim_kiem", "content": "chữ thường"},
]


def _client(handler, **kw) -> httpx.Client:
    return httpx.Client(transport=httpx.MockTransport(handler), **kw)


def test_gemini_convert_and_call(monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY", "k")
    system, contents = GeminiLLM.convert(CONVO)
    assert system == "hệ thống"
    assert [c["role"] for c in contents] == ["user", "model", "user"]
    # Lượt assistant không có phần gốc của Gemini: dựng lại, kèm chữ ký giả.
    assert contents[1]["parts"] == [
        {
            "functionCall": {"name": "tim_kiem", "args": {"query": "x"}},
            "thoughtSignature": FOREIGN_SIGNATURE,
        }
    ]
    resp = contents[2]["parts"]
    assert len(resp) == 2 and resp[0]["functionResponse"]["response"] == {
        "ket_qua": {"so_ket_qua": 1}
    }
    assert resp[1]["functionResponse"]["response"] == {"ket_qua": "chữ thường"}

    seen = {}

    def handler(req: httpx.Request) -> httpx.Response:
        seen["body"] = json.loads(req.content)
        seen["url"] = str(req.url)
        parts = [
            {"text": "nghĩ", "thought": True},
            {
                "functionCall": {"name": "tim_kiem", "args": {"query": "y"}},
                "thoughtSignature": "sig",
            },
        ]
        return httpx.Response(
            200,
            json={
                "candidates": [{"content": {"parts": parts}}],
                "usageMetadata": {
                    "promptTokenCount": 7,
                    "candidatesTokenCount": 2,
                    "thoughtsTokenCount": 3,
                },
            },
        )

    llm = GeminiLLM("gemini-test")
    llm.client = _client(handler)
    r = llm.call(CONVO[:2], tools=[TOOL])
    assert seen["url"].endswith("/models/gemini-test:generateContent")
    assert seen["body"]["tools"][0]["functionDeclarations"][0]["name"] == "tim_kiem"
    assert r.tool_calls == [ToolCall("call_1", "tim_kiem", {"query": "y"})]
    assert r.text == "" and (r.tokens_in, r.tokens_out) == (7, 5)
    # Lượt sau gửi lại nguyên các part gốc (có thoughtSignature).
    _, again = GeminiLLM.convert([{"role": "user", "content": "q"}, r.as_message()])
    assert again[1]["parts"][1]["thoughtSignature"] == "sig"


def _quota_body(quota_id: str, delay: str) -> dict:
    return {
        "error": {
            "code": 429,
            "details": [
                {
                    "@type": "type.googleapis.com/google.rpc.QuotaFailure",
                    "violations": [{"quotaId": quota_id}],
                },
                {"@type": "type.googleapis.com/google.rpc.RetryInfo", "retryDelay": delay},
            ],
        }
    }


def test_gemini_429_per_day_is_quota(monkeypatch):
    sleeps: list[float] = []
    monkeypatch.setattr("agent.llm.time.sleep", sleeps.append)
    monkeypatch.setenv("GEMINI_API_KEY", "k")
    llm = GeminiLLM("m")
    body = _quota_body("GenerateRequestsPerDayPerProjectPerModel-FreeTier", "20s")
    llm.client = _client(lambda req: httpx.Response(429, json=body))
    with pytest.raises(QuotaExceeded, match="PerDayPerProjectPerModel"):
        llm.call([{"role": "user", "content": "q"}])
    assert sleeps == []  # hết lượt ngày: không chờ


def test_gemini_429_per_minute_waits_then_succeeds(monkeypatch):
    sleeps: list[float] = []
    monkeypatch.setattr("agent.llm.time.sleep", sleeps.append)
    monkeypatch.setenv("GEMINI_API_KEY", "k")
    llm = GeminiLLM("m")
    calls = []
    ok = {"candidates": [{"content": {"parts": [{"text": "xong"}]}}], "usageMetadata": {}}

    def handler(req):
        calls.append(1)
        if len(calls) < 3:
            body = _quota_body("GenerateRequestsPerMinutePerProjectPerModel-FreeTier", "7.5s")
            return httpx.Response(429, json=body)
        return httpx.Response(200, json=ok)

    llm.client = _client(handler)
    before = rate_wait_seconds()
    assert llm.call([{"role": "user", "content": "q"}]).text == "xong"
    assert sleeps == [8.5, 8.5]
    assert rate_wait_seconds() - before == 17.0  # agent trừ phần này khỏi độ trễ


def test_429_without_info_gives_up(monkeypatch):
    sleeps: list[float] = []
    monkeypatch.setattr("agent.llm.time.sleep", sleeps.append)
    monkeypatch.setenv("GEMINI_API_KEY", "k")
    llm = GeminiLLM("m")
    llm.client = _client(lambda req: httpx.Response(429, text="quota"))
    with pytest.raises(QuotaExceeded):
        llm.call([{"role": "user", "content": "q"}])
    assert len(sleeps) == 6


def test_claude_convert_and_call(monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "k")
    system, msgs = ClaudeLLM.convert(CONVO)
    assert system == "hệ thống"
    assert [m["role"] for m in msgs] == ["user", "assistant", "user"]
    assert [b["type"] for b in msgs[2]["content"]] == ["tool_result", "tool_result"]

    def handler(req: httpx.Request) -> httpx.Response:
        body = json.loads(req.content)
        assert body["system"][0]["cache_control"] == {"type": "ephemeral"}
        assert body["tools"][0]["input_schema"]["type"] == "object"
        return httpx.Response(
            200,
            json={
                "content": [
                    {"type": "text", "text": "ok"},
                    {"type": "tool_use", "id": "t1", "name": "tim_kiem", "input": {"query": "z"}},
                ],
                "usage": {"input_tokens": 3, "output_tokens": 4, "cache_read_input_tokens": 10},
            },
        )

    llm = ClaudeLLM("claude-test")
    llm.client = _client(handler)
    r = llm.call(CONVO[:2], tools=[TOOL])
    assert r.text == "ok" and r.tool_calls == [ToolCall("t1", "tim_kiem", {"query": "z"})]
    assert r.tokens_in == 13


def test_ollama_call():
    def handler(req: httpx.Request) -> httpx.Response:
        body = json.loads(req.content)
        assert body["messages"][2]["tool_calls"][0]["function"]["name"] == "tim_kiem"
        assert body["messages"][3] == {
            "role": "tool",
            "content": '{"so_ket_qua": 1}',
            "tool_name": "tim_kiem",
        }
        return httpx.Response(
            200,
            json={
                "message": {
                    "content": "",
                    "tool_calls": [
                        {"function": {"name": "doc_dieu", "arguments": '{"ids": ["dieu:a"]}'}}
                    ],
                },
                "prompt_eval_count": 5,
                "eval_count": 1,
            },
        )

    llm = OllamaLLM("qwen-test")
    llm.client = _client(handler, base_url="http://x")
    r = llm.call(CONVO[:4], tools=[TOOL])
    assert r.tool_calls == [ToolCall("call_0", "doc_dieu", {"ids": ["dieu:a"]})]


class _Flaky:
    """LLM giả: lần lượt ném lỗi hoặc trả lời theo danh sách."""

    provider = "fake"

    def __init__(self, model: str, script: list):
        self.model = model
        self.script = list(script)
        self.calls = 0

    def call(self, *a, **k):
        self.calls += 1
        item = self.script.pop(0) if self.script else LLMResponse(text=self.model)
        if isinstance(item, Exception):
            raise item
        return item


def test_fallback_chain_quota_and_overload(monkeypatch):
    day = ["2026-11-29"]
    monkeypatch.setattr("agent.llm.pacific_day", lambda *a: day[0])
    main = _Flaky("chinh", [QuotaExceeded("429 ngày")])
    lite = _Flaky("du-phong-1", [Unavailable("503"), LLMResponse(text="lite")])
    local = _Flaky("local", [])
    fb = FallbackLLM(main, [lite, local])
    q = [{"role": "user", "content": "q"}]
    # chính hết lượt, dự phòng 1 quá tải → dùng local cho lượt này
    assert fb.call(q).text == "local" and fb.model == "local"
    assert [(s["model"], s["loai"]) for s in fb.switches] == [
        ("fake/chinh", "het_luot"),
        ("fake/du-phong-1", "qua_tai"),
    ]
    # lượt sau: bỏ model chính (hết lượt hôm nay), thử lại dự phòng 1
    assert fb.call(q).text == "lite" and fb.model == "du-phong-1"
    assert main.calls == 1
    # sang ngày mới: dùng lại model chính
    day[0] = "2026-11-30"
    assert fb.call(q).text == "chinh" and main.calls == 2
    # mọi model hết lượt → QuotaExceeded để agent báo hết lượt
    only = FallbackLLM(_Flaky("a", [QuotaExceeded("x")]), [])
    with pytest.raises(QuotaExceeded):
        only.call(q)
    with pytest.raises(QuotaExceeded, match="mọi model"):
        only.call(q)


def test_fallback_chain_config():
    cfg = {
        "gemini_model": "g",
        "fallback": ["gemini:gemini-3.1-flash-lite", "ollama:qwen2.5:7b-instruct", "ollama"],
        "ollama_model": "qwen-mac-dinh",
    }
    assert fallback_chain(cfg) == [
        ("gemini", "gemini-3.1-flash-lite"),
        ("ollama", "qwen2.5:7b-instruct"),
        ("ollama", "qwen-mac-dinh"),
    ]
    assert fallback_chain({"fallback_provider": "ollama", "ollama_model": "q"}) == [("ollama", "q")]
    assert fallback_chain({}) == []


def test_gemini_503_is_unavailable(monkeypatch):
    monkeypatch.setattr("agent.llm.time.sleep", lambda s: None)
    monkeypatch.setenv("GEMINI_API_KEY", "k")
    llm = GeminiLLM("m")
    llm.client = _client(lambda req: httpx.Response(503, text="overloaded"))
    with pytest.raises(Unavailable):
        llm.call([{"role": "user", "content": "q"}])


@pytest.mark.parametrize(
    ("status", "body"),
    [(401, '{"reason": "ACCOUNT_STATE_INVALID"}'), (403, "denied"), (400, "API_KEY_INVALID")],
)
def test_gemini_rejected_key_is_key_invalid(status, body):
    llm = GeminiLLM("m", api_key="k")
    llm.client = _client(lambda req: httpx.Response(status, text=body))
    with pytest.raises(KeyInvalid):
        llm.call([{"role": "user", "content": "q"}])


def test_fallback_skips_rejected_key_for_session(monkeypatch):
    day = ["2026-11-29"]
    monkeypatch.setattr("agent.llm.pacific_day", lambda *a: day[0])
    bad = _Flaky("k1", [KeyInvalid("401")])
    good = _Flaky("k2", [])
    fb = FallbackLLM(bad, [good])
    q = [{"role": "user", "content": "q"}]
    assert fb.call(q).text == "k2" and fb.switches[0]["loai"] == "khoa_loi"
    day[0] = "2026-11-30"  # sang ngày mới vẫn không thử lại khóa bị từ chối
    assert fb.call(q).text == "k2" and bad.calls == 1
    # khóa này hết lượt, khóa kia bị từ chối → báo hết lượt
    mixed = FallbackLLM(_Flaky("a", [QuotaExceeded("429")]), [_Flaky("b", [KeyInvalid("401")])])
    with pytest.raises(QuotaExceeded):
        mixed.call(q)


def test_gemini_raw_only_for_same_model():
    msg = {
        "role": "assistant",
        "content": "",
        "tool_calls": [{"id": "c", "name": "tim_kiem", "args": {"query": "x"}}],
        "_raw": [
            {"functionCall": {"name": "tim_kiem", "args": {"query": "x"}}, "thoughtSignature": "s"}
        ],
        "_provider": "gemini",
        "_model": "gemini-a",
    }
    _, same = GeminiLLM.convert([msg], "gemini-a")
    assert same[0]["parts"][0]["thoughtSignature"] == "s"
    _, other = GeminiLLM.convert([msg], "gemini-b")
    assert other[0]["parts"][0]["thoughtSignature"] == FOREIGN_SIGNATURE
    _, from_ollama = GeminiLLM.convert([{**msg, "_provider": "ollama", "_raw": None}], "gemini-a")
    assert from_ollama[0]["parts"][0]["thoughtSignature"] == FOREIGN_SIGNATURE


def test_gemini_keys_order_labels_dedupe(monkeypatch):
    monkeypatch.setenv("GEMINI_API_KEY_10", "c")
    monkeypatch.setenv("GEMINI_API_KEY_2", "b")
    monkeypatch.setenv("GEMINI_API_KEY", "a")
    monkeypatch.setenv("GEMINI_API_KEY_3", "a")  # trùng khóa đầu: bỏ
    monkeypatch.setenv("GEMINI_API_KEY_4", " ")  # rỗng: bỏ
    assert gemini_keys() == [("", "a"), ("k2", "b"), ("k10", "c")]


def test_get_llm_rotates_keys_then_models(monkeypatch, tmp_path: Path):
    monkeypatch.setenv("GEMINI_API_KEY", "a")
    monkeypatch.setenv("GEMINI_API_KEY_2", "b")
    cfg = {
        "llm": {
            "provider": "gemini",
            "gemini_model": "lite-35",
            "gemini_daily_limit": 1,
            "fallback": ["gemini:lite-31", "ollama:qwen2.5:7b-instruct"],
            "chuyen_gia_model": "flash-36",
        }
    }
    logs = LogStore(tmp_path / "l.db")
    llm = get_llm(cfg, "chinh", logs=logs)
    assert [(x.model, x.key_label, x.usage_name) for x in llm.chain] == [
        ("lite-35", "", "lite-35"),
        ("lite-35", "k2", "lite-35#k2"),
        ("lite-31", "", "lite-31"),
        ("lite-31", "k2", "lite-31#k2"),
        ("qwen2.5:7b-instruct", "", "qwen2.5:7b-instruct"),
    ]
    assert [x.inner.api_key for x in llm.chain[:2]] == ["a", "b"]
    # chuyên gia: cùng model qua các khóa, không sang model khác
    expert = get_llm(cfg, "chuyen_gia", logs=logs)
    assert [(x.model, x.key_label) for x in expert.chain] == [("flash-36", ""), ("flash-36", "k2")]

    # khóa 1 hết lượt (đếm local) → khóa 2 cùng model, đếm riêng
    for x in llm.chain[:2]:
        x.inner = FakeLLM([LLMResponse(text=x.key_label or "k1")], model="lite-35")
    q = [{"role": "user", "content": "q"}]
    logs.add_usage(pacific_day(), "gemini", "lite-35", 0, 0)
    assert llm.call(q).text == "k2"
    assert logs.usage(pacific_day(), "gemini") == {"lite-35": 1, "lite-35#k2": 1}
    assert llm.switches[0]["model"] == "gemini/lite-35"


def test_gemini_raw_only_for_same_key():
    msg = {
        "role": "assistant",
        "content": "",
        "tool_calls": [{"id": "c", "name": "t", "args": {}}],
        "_raw": [{"functionCall": {"name": "t", "args": {}}, "thoughtSignature": "s"}],
        "_provider": "gemini",
        "_model": "m",
        "_key": "",
    }
    _, same = GeminiLLM.convert([msg], "m", "")
    assert same[0]["parts"][0]["thoughtSignature"] == "s"
    _, other_key = GeminiLLM.convert([msg], "m", "k2")
    assert other_key[0]["parts"][0]["thoughtSignature"] == FOREIGN_SIGNATURE


def test_tracked_cached_fallback(tmp_path: Path):
    logs = LogStore(tmp_path / "logs.db")
    fake = FakeLLM([LLMResponse(text="1", tokens_in=2), LLMResponse(text="2")])
    tracked = TrackedLLM(fake, logs, daily_limit=1)
    assert tracked.call([{"role": "user", "content": "a"}]).text == "1"
    assert logs.usage(pacific_day()) == {"fake-1": 1}
    with pytest.raises(QuotaExceeded):
        tracked.call([{"role": "user", "content": "b"}])

    backup = FakeLLM([LLMResponse(text="dự phòng")], model="backup")
    fb = FallbackLLM(tracked, backup)
    assert fb.call([{"role": "user", "content": "c"}]).text == "dự phòng"
    assert fb.model == "backup"

    cache_inner = FakeLLM([LLMResponse(text="x", tool_calls=[ToolCall("c", "t", {"a": 1})])])
    cached = CachedLLM(cache_inner, logs)
    a = cached.call([{"role": "user", "content": "q"}], tools=[TOOL])
    b = cached.call([{"role": "user", "content": "q"}], tools=[TOOL])
    assert not a.cached and b.cached and b.tool_calls == a.tool_calls
    assert len(cache_inner.calls) == 1
