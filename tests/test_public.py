"""Chế độ công khai: giới hạn lượt, IP sau proxy, chặn toàn văn, ẩn /docs, tắt tool, Turnstile."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from agent.llm import FakeLLM, LLMResponse, ToolCall, pacific_day
from agent.loop import Agent, deep_merge
from agent.policies import AgentConfig
from api.main import create_app
from engine.graph import Graph
from engine.store import LogStore, Store
from engine.userstore import SqliteUserStore

BASE = {
    "llm": {
        "provider": "gemini",
        "gemini_model": "m",
        "gemini_daily_limit": 100,
        "fallback": ["gemini:m2"],
    },
    "agent": {"data_as_of": "21/7/2026"},
    "api": {"session_max_questions": 50},
}
PUBLIC = deep_merge(
    BASE,
    {
        "agent": {"tat_tool": ["mo_van_ban_goc"]},
        "public": {
            "bat": True,
            "ip_moi_phut": 3,
            "ip_moi_ngay": 5,
            "du_tru": 40,
            "proxy_tin_cay": ["127.0.0.1/32"],
        },
    },
)
LOCAL = ("127.0.0.1", 40000)  # Funnel proxy tới 127.0.0.1
OUTSIDE = ("203.0.113.5", 40000)  # kết nối thẳng từ máy khác


def _agent(store: Store, graph: Graph, cfg: dict) -> Agent:
    def fn(messages, tools):
        if messages[-1]["role"] == "user":
            return LLMResponse(tool_calls=[ToolCall("c1", "doc_dieu", {"ids": ["dieu:r02"]})])
        return LLMResponse(
            text=json.dumps({"y": [{"noi_dung": "Hợp đồng.", "trich_dan": ["dieu:r02"]}]})
        )

    return Agent(store, graph, FakeLLM(fn=fn), AgentConfig.from_config(cfg))


class Clock:
    def __init__(self):
        self.t, self.d = 1000.0, "2026-12-01"

    def now(self) -> float:
        return self.t

    def day(self) -> str:
        return self.d


@pytest.fixture
def make(fixture_db: Path, tmp_path: Path):
    store = Store(fixture_db)
    graph = Graph.load(store)

    def build(cfg=PUBLIC, client=LOCAL, **kw):
        n = len(list(tmp_path.iterdir()))
        logs = LogStore(tmp_path / f"logs-{n}.db")
        users = SqliteUserStore(tmp_path / f"user-{n}.db")
        clock = kw.pop("clock", Clock())
        app = create_app(
            cfg,
            store,
            graph,
            logs,
            agent=_agent(store, graph, cfg),
            web_dist=None,
            clock=clock.now,
            day=clock.day,
            users=users,
            **kw,
        )
        c = TestClient(app, client=client)
        c.logs, c.clock, c.users = logs, clock, users
        return c

    return build


def ask(c: TestClient, session: str = "s1", **headers) -> tuple[int, dict]:
    r = c.post(
        "/api/chat", json={"cau_hoi": "Hợp đồng là gì?", "session_id": session}, headers=headers
    )
    return r.status_code, (r.json() if r.status_code != 200 else {}) | {"_h": dict(r.headers)}


def test_docs_hidden_only_in_public(make):
    pub, local = make(), make(BASE)
    for path in ("/docs", "/redoc", "/openapi.json"):
        assert pub.get(path).status_code == 404
        assert local.get(path).status_code == 200
    h = pub.get("/health").json()
    assert h["cong_khai"] is True and h["turnstile_site_key"] is None
    assert local.get("/health").json()["cong_khai"] is False


def test_full_text_forbidden_in_public(make):
    pub, local = make(), make(BASE)
    r = pub.get("/api/van-ban/vb:100/toan-van")
    assert r.status_code == 403 and r.json()["detail"]["ma"] == "khong_cong_khai"
    meta = pub.get("/api/van-ban/vb:100")
    assert meta.status_code == 200 and meta.json()["co_toan_van"] is False
    assert local.get("/api/van-ban/vb:100/toan-van").status_code == 200


def test_ip_per_minute_and_per_day(make):
    c = make()
    for i in range(3):
        assert ask(c, f"s{i}")[0] == 200
    code, body = ask(c, "s9")
    assert code == 429 and body["detail"]["ma"] == "qua_nhanh"
    assert int(body["_h"]["retry-after"]) > 0
    c.clock.t += 61  # qua cửa sổ 60 giây
    assert ask(c, "s10")[0] == 200
    c.clock.t += 61
    assert ask(c, "s11")[0] == 200  # câu thứ 5 trong ngày
    c.clock.t += 61
    code, body = ask(c, "s12")
    assert code == 429 and body["detail"]["ma"] == "het_luot_ngay_ip"
    c.clock.d = "2026-12-02"  # sang ngày mới (15:00 giờ Việt Nam)
    assert ask(c, "s13")[0] == 200


def test_daily_budget_reserve(make):
    c = make()
    day = pacific_day()
    for _ in range(100):  # model chính hết lượt; dự phòng còn 100 - 61 = 39 < du_tru 40
        c.logs.add_usage(day, "gemini", "m", 0, 0)
    for _ in range(61):
        c.logs.add_usage(day, "gemini", "m2", 0, 0)
    code, body = ask(c)
    assert code == 429 and body["detail"]["ma"] == "het_luot_ngay"
    assert "15:00 giờ Việt Nam" in body["detail"]["thong_bao"]


def test_session_limit_without_basic_auth(make):
    cfg = deep_merge(PUBLIC, {"api": {"session_max_questions": 2}})
    c = make(cfg)
    assert ask(c)[0] == 200 and ask(c)[0] == 200
    c.clock.t += 61
    code, body = ask(c)
    assert code == 429 and body["detail"]["ma"] == "het_luot_phien"


def test_real_ip_only_from_trusted_proxy(make):
    # Sau proxy tin cậy: mỗi X-Forwarded-For là một người, đếm riêng.
    c = make()
    for i in range(3):
        assert ask(c, f"a{i}", **{"X-Forwarded-For": "198.51.100.1"})[0] == 200
    assert ask(c, "a9", **{"X-Forwarded-For": "198.51.100.1"})[0] == 429
    assert ask(c, "b0", **{"X-Forwarded-For": "198.51.100.2"})[0] == 200
    # Kết nối thẳng từ máy lạ: header giả không đổi được IP dùng để đếm.
    # Phiên chỉ lưu IP đã băm, không lưu IP thô.
    q = c.users.get_query(1)
    with c.users._tx() as cur:
        ip_bam = cur.execute("SELECT ip_bam FROM phien").fetchall()
    assert q["phien_id"] and ip_bam and all(r[0] and "198.51" not in r[0] for r in ip_bam)
    o = make(client=OUTSIDE)
    for i in range(3):
        assert ask(o, f"o{i}", **{"X-Forwarded-For": f"10.0.0.{i}"})[0] == 200
    assert ask(o, "o9", **{"X-Forwarded-For": "10.0.0.99"})[0] == 429


def test_client_ip_and_funnel_marker():
    from starlette.requests import Request

    from api.client_ip import client_ip, parse_networks, qua_funnel

    nets = parse_networks(["127.0.0.1/32"])

    def req(host: str, headers: dict[str, str]) -> Request:
        raw = [(k.lower().encode(), v.encode()) for k, v in headers.items()]
        return Request({"type": "http", "client": (host, 1), "headers": raw})

    funnel = {"X-Forwarded-For": "198.51.100.7", "Tailscale-Funnel-Request": "?1"}
    assert client_ip(req("127.0.0.1", funnel), nets) == "198.51.100.7"
    assert qua_funnel(req("127.0.0.1", funnel), nets)
    assert not qua_funnel(req("127.0.0.1", {}), nets)  # trong tailnet hoặc trên máy chủ
    assert client_ip(req("203.0.113.5", funnel), nets) == "203.0.113.5"
    assert not qua_funnel(req("203.0.113.5", funnel), nets)
    assert client_ip(req("127.0.0.1", {"X-Forwarded-For": "rác"}), nets) == "127.0.0.1"


def test_ip_hash_daily_salt():
    from api.client_ip import IpHasher

    day = ["2026-12-01"]
    h = IpHasher(day=lambda: day[0])
    a = h("198.51.100.7")
    assert a == h("198.51.100.7") and a != h("198.51.100.8") and "198" not in a
    day[0] = "2026-12-02"
    assert h("198.51.100.7") != a  # muối đổi theo ngày


def test_public_agent_has_no_open_document_tool(fixture_db: Path):
    store = Store(fixture_db)
    graph = Graph.load(store)
    agent = _agent(store, graph, PUBLIC)
    assert "mo_van_ban_goc" not in [t.name for t in agent.tools]
    assert "doc_van_ban" in [t.name for t in agent.tools]

    from agent.policies import Budget
    from agent.tools import AgentState, ToolContext, run_tool

    events: list = []
    ctx = ToolContext(
        store,
        graph,
        agent.cfg,
        AgentState(Budget.from_config(agent.cfg)),
        emit=lambda *e: events.append(e),
    )
    res, _ = run_tool(ctx, "mo_van_ban_goc", {"doc_id": "vb:100"})
    assert "loi" in res and events == []  # model gọi tool đã tắt: báo lỗi, không mở gì


def test_doc_van_ban_step_summary_has_no_excerpt(fixture_db: Path):
    from agent.policies import Budget
    from agent.tools import AgentState, ToolContext, run_tool, summarize_result

    store = Store(fixture_db)
    graph = Graph.load(store)
    cfg = AgentConfig()
    ctx = ToolContext(store, graph, cfg, AgentState(Budget.from_config(cfg)))
    res, _ = run_tool(ctx, "doc_van_ban", {"doc_id": "vb:100", "dieu": "2"})
    line = summarize_result("doc_van_ban", res)
    assert res["doan"][:30] not in line and "theo_dieu" in line


def test_turnstile_first_question_of_session(make):
    calls: list[tuple[str, str | None]] = []

    def verify(token: str, ip: str | None) -> bool:
        calls.append((token, ip))
        return token == "dung"

    c = make(turnstile=verify)

    def post(session: str, token: str | None) -> int:
        body = {"cau_hoi": "Hợp đồng là gì?", "session_id": session, "turnstile": token}
        return c.post("/api/chat", json=body).status_code

    assert post("t1", None) == 403
    assert post("t1", "sai") == 403
    assert post("t1", "dung") == 200
    c.clock.t += 61
    assert post("t1", None) == 200  # đã qua ở câu đầu của phiên: không kiểm lại
    assert [t for t, _ in calls] == ["sai", "dung"]


def test_usage_endpoint(make):
    c = make()
    assert ask(c, "u1")[0] == 200 and ask(c, "u1")[0] == 200
    u = c.get("/api/luot", params={"session_id": "u1"}).json()
    assert u["cong_khai"] is True
    assert u["ip"] == {"phut": 2, "gioi_han_phut": 3, "hom_nay": 2, "gioi_han_ngay": 5}
    assert u["phien"] == {"da_dung": 2, "gioi_han": 50}
    assert u["he_thong"]["du_tru"] == 40 and u["he_thong"]["het"] is False
    assert u["lam_moi_luc"] == "15:00 giờ Việt Nam"
    c.clock.t += 61
    assert c.get("/api/luot").json()["ip"]["phut"] == 0  # qua cửa sổ 60 giây
    # Gần hết ngân sách Gemini cả ngày: báo "het" để giao diện cảnh báo trước.
    day = pacific_day()
    for _ in range(100):
        c.logs.add_usage(day, "gemini", "m", 0, 0)
    for _ in range(61):
        c.logs.add_usage(day, "gemini", "m2", 0, 0)
    assert c.get("/api/luot").json()["he_thong"] == {"con_lai": 39, "du_tru": 40, "het": True}
    # Chạy local: không có giới hạn theo IP.
    local = make(BASE)
    lu = local.get("/api/luot").json()
    assert lu["cong_khai"] is False and lu["ip"]["gioi_han_ngay"] is None
