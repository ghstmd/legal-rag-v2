"""api/main.py với TestClient, agent dùng FakeLLM."""

from __future__ import annotations

import base64
import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from agent.llm import FakeLLM, LLMResponse, ToolCall
from agent.loop import Agent
from api.main import create_app
from api.sse import chunk_text, format_event
from engine.graph import Graph
from engine.store import LogStore, Store
from engine.userstore import SqliteUserStore

CFG = {
    "llm": {"provider": "gemini", "gemini_model": "m", "gemini_daily_limit": 250},
    "agent": {"data_as_of": "21/7/2026"},
    "api": {"session_max_questions": 1},
}


def _fake_agent(store: Store, graph: Graph) -> Agent:
    def fn(messages, tools):
        last = messages[-1]
        if last["role"] == "user":
            return LLMResponse(tool_calls=[ToolCall("c1", "doc_dieu", {"ids": ["dieu:r02"]})])
        return LLMResponse(
            text=json.dumps(
                {"y": [{"noi_dung": "Hợp đồng là sự thỏa thuận.", "trich_dan": ["dieu:r02"]}]}
            )
        )

    return Agent(store, graph, FakeLLM(fn=fn))


@pytest.fixture
def client(fixture_db: Path, tmp_path: Path):
    store = Store(fixture_db)
    graph = Graph.load(store)
    logs = LogStore(tmp_path / "logs.db")
    users = SqliteUserStore(tmp_path / "user.db")
    app = create_app(
        CFG, store, graph, logs, agent=_fake_agent(store, graph), web_dist=None, users=users
    )
    with TestClient(app) as c:
        c.logs, c.users = logs, users
        yield c


def _events(text: str) -> list[tuple[str, dict]]:
    out = []
    for block in text.strip().split("\n\n"):
        lines = dict(
            line.split(": ", 1)
            for line in block.splitlines()
            if ": " in line and not line.startswith(":")
        )
        if "event" in lines:
            out.append((lines["event"], json.loads(lines["data"])))
    return out


def test_sse_helpers():
    assert format_event("token", {"text": "á"}) == 'event: token\ndata: {"text": "á"}\n\n'
    assert "".join(chunk_text("một hai ba bốn năm", size=7)) == "một hai ba bốn năm"


def test_chat_stream(client: TestClient):
    r = client.post("/api/chat", json={"cau_hoi": "Hợp đồng là gì?", "session_id": "s"})
    assert r.status_code == 200 and r.headers["content-type"].startswith("text/event-stream")
    ev = _events(r.text)
    names = [n for n, _ in ev]
    assert names[0] == "buoc" and "buoc_xong" in names and "token" in names
    assert names[-2:] == ["trich_dan", "ket_thuc"]
    end = ev[-1][1]
    assert end["loai"] == "tra_loi" and end["trich_dan"][0]["id"] == "dieu:r02"
    assert end["query_id"] == 1
    text = "".join(d["text"] for n, d in ev if n == "token")
    assert text == end["markdown"]
    q = client.users.get_query(end["query_id"])
    assert q["noi_dung"] == "Hợp đồng là gì?" and q["tra_loi"]["loai"] == "tra_loi"
    assert [b["tool"] for b in q["buoc"]] == ["doc_dieu"] and q["phien_id"]
    body = {"query_id": end["query_id"], "session_id": "s", "dung": True}
    assert client.post("/api/phan-hoi", json=body).json() == {"id": 1, "cap_nhat": False}
    assert client.users.get_query(end["query_id"])["phan_hoi"][0]["dung"] is True


def test_chat_limits(client: TestClient):
    assert client.post("/api/chat", json={"cau_hoi": "x" * 2001}).status_code == 413
    assert client.post("/api/chat", json={"cau_hoi": ""}).status_code == 422


def test_data_endpoints(client: TestClient):
    d = client.get("/api/dieu/dieu:r01").json()
    assert d["ten"].startswith("Điều 1.1.LQ.1") and [b["id"] for b in d["breadcrumb"]] == [
        "cd:1",
        "dm:s1",
        "ch:s1:1",
    ]
    assert d["van_ban_nguon"][0]["so_hieu"] == "10/2020/QH14" and d["loi_thoi"]["muc"] == "manh"
    assert client.get("/api/dieu/khong_co").status_code == 404
    root = client.get("/api/cay/goc").json()
    assert [c["id"] for c in root["con"]] == ["cd:1", "cd:2"]
    sub = client.get("/api/cay/cd:1").json()
    assert sub["con"][0]["tom_tat"].startswith("Quy định về giao kết")
    vb = client.get("/api/van-ban/vb:100").json()
    assert vb["so_hieu"] == "10/2020/QH14" and vb["co_toan_van"]
    assert {x["id"] for x in vb["bi_tac_dong_boi"]} == {"vb:200", "vb:1100"}
    tv = client.get("/api/van-ban/vb:100/toan-van", params={"dieu": "2"}).json()
    assert tv["dieu"].startswith("Điều 2.") and "2" in tv["vi_tri_dieu"]
    hits = client.get("/api/tim-kiem", params={"q": "giải thích từ ngữ"}).json()["ket_qua"]
    assert hits[0]["id"] == "dieu:r02"


def test_llm_status_one_key(monkeypatch, tmp_path: Path):
    from agent.llm import pacific_day
    from api.quota import llm_status

    monkeypatch.setenv("GEMINI_API_KEY", "a")
    logs = LogStore(tmp_path / "l.db")
    for name in ("m", "m", "m#k2"):  # bộ đếm cũ của khóa phụ không còn được tính
        logs.add_usage(pacific_day(), "gemini", name, 0, 0)
    st = llm_status(CFG, logs)
    assert "so_khoa" not in st and "theo_khoa" not in st
    assert st["da_dung_hom_nay"] == 2 and st["con_lai"] == 248


def test_health_and_index(client: TestClient):
    h = client.get("/health").json()
    assert h["trang_thai"] == "ok" and h["du_lieu_tinh_den"] == "21/7/2026"
    assert h["llm"]["han_muc"] == 250 and h["llm_san_sang"]
    assert h["xep_lai_theo_nghia"]["trang_thai"] == "tat"  # fixture không có vec_dieu
    assert h["luu_nguoi_dung"] == "sqlite"
    assert "Legal RAG v2" in client.get("/").text
    assert isinstance(client.get("/api/eval").json(), dict)


def test_basic_auth_and_session_limit(fixture_db: Path, tmp_path: Path, monkeypatch):
    monkeypatch.setenv("API_USER", "u")
    monkeypatch.setenv("API_PASS", "p")
    store = Store(fixture_db)
    graph = Graph.load(store)
    app = create_app(
        CFG,
        store,
        graph,
        LogStore(tmp_path / "l.db"),
        agent=_fake_agent(store, graph),
        web_dist=None,
    )
    with TestClient(app) as c:
        assert c.get("/api/cay/goc").status_code == 401
        assert c.get("/health").status_code == 200
        auth = {"Authorization": "Basic " + base64.b64encode(b"u:p").decode()}
        assert c.get("/api/cay/goc", headers=auth).status_code == 200
        assert (
            c.post("/api/chat", json={"cau_hoi": "a", "session_id": "x"}, headers=auth).status_code
            == 200
        )
        assert (
            c.post("/api/chat", json={"cau_hoi": "b", "session_id": "x"}, headers=auth).status_code
            == 429
        )


def test_no_llm_configured(fixture_db: Path, tmp_path: Path, monkeypatch):
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.setattr("agent.llm.load_dotenv", lambda *a, **k: None)
    monkeypatch.setattr("api.main.load_dotenv", lambda *a, **k: None)
    store = Store(fixture_db)
    cfg = {**CFG, "llm": {**CFG["llm"], "fallback": []}}
    app = create_app(cfg, store, Graph.load(store), LogStore(tmp_path / "l.db"), web_dist=None)
    with TestClient(app) as c:
        r = c.post("/api/chat", json={"cau_hoi": "a"})
        assert r.status_code == 503 and "GEMINI_API_KEY" in r.json()["detail"]
        assert c.get("/health").json()["llm_san_sang"] is False


def test_chat_json_mode(client: TestClient):
    """?stream=0: một JSON khi xong (cho đường truyền đệm SSE), cùng nội dung với ket_thuc."""
    r = client.post(
        "/api/chat", params={"stream": 0}, json={"cau_hoi": "Hợp đồng là gì?", "session_id": "s"}
    )
    assert r.status_code == 200 and r.headers["content-type"].startswith("application/json")
    d = r.json()
    assert d["loai"] == "tra_loi" and d["trich_dan"][0]["id"] == "dieu:r02"
    assert [b["tool"] for b in d["buoc"]] == ["doc_dieu"] and d["buoc"][0]["tom_tat"]
    assert client.users.get_query(d["query_id"])["noi_dung"] == "Hợp đồng là gì?"
