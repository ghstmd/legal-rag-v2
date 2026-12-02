"""Phản hồi qua API, trang quản trị /quan-tri, xuất ứng viên eval từ phản hồi."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from agent.llm import FakeLLM, LLMResponse, ToolCall
from agent.loop import Agent, deep_merge
from agent.policies import AgentConfig
from api.main import create_app
from engine.graph import Graph
from engine.store import LogStore, Store
from engine.userstore import SqliteUserStore

CFG = {
    "llm": {"provider": "gemini", "gemini_model": "m", "gemini_daily_limit": 100, "fallback": []},
    "agent": {"data_as_of": "21/7/2026"},
}
PUBLIC = deep_merge(CFG, {"public": {"bat": True, "phan_hoi_moi_phut": 3}})
S1 = "11111111-1111-4111-8111-111111111111"
S2 = "22222222-2222-4222-8222-222222222222"
SAME = {"Origin": "http://testserver"}


@pytest.fixture
def make(fixture_db: Path, tmp_path: Path):
    store = Store(fixture_db)
    graph = Graph.load(store)

    def fn(messages, tools):
        if messages[-1]["role"] == "user":
            return LLMResponse(tool_calls=[ToolCall("c1", "doc_dieu", {"ids": ["dieu:r02"]})])
        return LLMResponse(
            text=json.dumps({"y": [{"noi_dung": "Hợp đồng.", "trich_dan": ["dieu:r02"]}]})
        )

    def build(cfg=CFG) -> TestClient:
        n = len(list(tmp_path.iterdir()))
        users = SqliteUserStore(tmp_path / f"user-{n}.db")
        logs = LogStore(tmp_path / f"logs-{n}.db")
        agent = Agent(store, graph, FakeLLM(fn=fn), AgentConfig.from_config(cfg))
        app = create_app(cfg, store, graph, logs, agent=agent, web_dist=None, users=users)
        c = TestClient(app)
        c.users, c.logs = users, logs
        return c

    return build


def ask(c: TestClient, session: str = S1, q: str = "Hợp đồng là gì?") -> int:
    r = c.post("/api/chat", json={"cau_hoi": q, "session_id": session})
    assert r.status_code == 200
    end = next(b for b in r.text.split("\n\n") if b.startswith("event: ket_thuc"))
    return json.loads(end.split("data: ", 1)[1])["query_id"]


def send(c: TestClient, qid: int, session: str = S1, **kw):
    return c.post("/api/phan-hoi", json={"query_id": qid, "session_id": session, **kw})


def test_feedback_submit_update_and_permissions(make):
    c = make()
    qid = ask(c)
    r = send(c, qid, dung=False, ly_do=["sai_noi_dung", "khac"], ghi_chu="  sai mức  ")
    assert r.status_code == 200 and r.json()["cap_nhat"] is False
    r2 = send(c, qid, dung=True)
    assert r2.json() == {"id": r.json()["id"], "cap_nhat": True}
    (fb,) = c.users.get_query(qid)["phan_hoi"]
    assert fb["dung"] is True and fb["ly_do"] == [] and fb["ghi_chu"] is None
    # Báo một điều trích sai: phản hồi riêng.
    r3 = send(c, qid, dung=False, ly_do=["trich_dan_sai"], dieu_id="dieu:r02")
    assert r3.status_code == 200 and r3.json()["id"] != r.json()["id"]

    other = send(c, qid, session=S2, dung=False)
    assert other.status_code == 403 and other.json()["detail"]["ma"] == "khac_phien"
    missing = send(c, 999, dung=True)
    assert missing.status_code == 404 and missing.json()["detail"]["ma"] == "khong_co_cau_hoi"
    assert send(c, qid, dung=False, ly_do=["vo_ly"]).status_code == 422
    assert send(c, qid, dung=False, ghi_chu="x" * 2001).status_code == 422
    assert send(c, qid, dung=False, dieu_id="<script>").status_code == 422
    assert c.post("/api/phan-hoi", json={"query_id": qid, "dung": True}).status_code == 422


def test_feedback_rate_limit_in_public(make):
    c = make(PUBLIC)
    qid = ask(c)
    for _ in range(3):
        assert send(c, qid, dung=True).status_code == 200
    r = send(c, qid, dung=True)
    assert r.status_code == 429 and r.json()["detail"]["ma"] == "qua_nhanh"
    assert int(r.headers["retry-after"]) > 0
    # Chạy local không giới hạn.
    local = make()
    q2 = ask(local)
    assert all(send(local, q2, dung=True).status_code == 200 for _ in range(5))


def test_delete_conversation(make):
    c = make()
    a, b = ask(c), ask(c, q="Thừa kế là gì?")
    keep = ask(c, session=S2)
    send(c, a, dung=False, ly_do=["khac"])
    r = c.post("/api/hoi-thoai/xoa", json={"session_id": S1})
    assert r.status_code == 200 and r.json() == {"xoa_cau_hoi": 2}
    assert c.users.get_query(a) is None and c.users.get_query(b) is None
    assert c.users.get_query(keep) is not None
    assert c.post("/api/hoi-thoai/xoa", json={"session_id": S1}).json() == {"xoa_cau_hoi": 0}
    assert c.post("/api/hoi-thoai/xoa", json={"session_id": ""}).status_code == 422
    # Khi công khai: chung giới hạn với phản hồi (3 mỗi phút trong cấu hình test).
    p = make(PUBLIC)
    codes = [p.post("/api/hoi-thoai/xoa", json={"session_id": S1}).status_code for _ in range(4)]
    assert codes == [200, 200, 200, 429]


# ----------------------------------------------------------------- trang quản trị


@pytest.fixture
def admin_env(monkeypatch):
    monkeypatch.setenv("ADMIN_USER", "qt")
    monkeypatch.setenv("ADMIN_PASS", "mk")


def test_admin_off_without_password(make):
    c = make()
    assert c.get("/quan-tri").status_code == 404


def login(c: TestClient, user: str = "qt", pw: str = "mk", tiep: str = "/quan-tri"):
    data = {"ten": user, "mat_khau": pw, "tiep": tiep}
    return c.post("/quan-tri/dang-nhap", data=data, headers=SAME, follow_redirects=False)


def test_admin_login(make, admin_env):
    c = make()
    # Chưa đăng nhập: GET chuyển sang trang đăng nhập (giữ đường dẫn), POST bị từ chối.
    r = c.get("/quan-tri/tim?chu=x", follow_redirects=False)
    assert r.status_code == 303
    assert r.headers["location"] == "/quan-tri/dang-nhap?tiep=/quan-tri/tim%3Fchu%3Dx"
    assert "Đăng nhập" in c.get(r.headers["location"]).text
    assert c.post("/quan-tri/cau-hoi/1/xoa", headers=SAME).status_code == 401

    bad = login(c, pw="sai")
    assert bad.status_code == 303 and "loi=" in bad.headers["location"]
    assert "qt_phien" not in c.cookies
    ok = login(c, tiep="/quan-tri/tim")
    assert ok.status_code == 303 and ok.headers["location"] == "/quan-tri/tim"
    cookie = ok.headers["set-cookie"]
    assert "HttpOnly" in cookie and "SameSite=strict" in cookie and "Path=/quan-tri" in cookie
    assert "Secure" not in cookie  # http; qua https (X-Forwarded-Proto) thì có Secure
    r = c.get("/quan-tri")
    assert r.status_code == 200 and "Phản hồi" in r.text and "Đăng xuất" in r.text
    assert "Kết nối này tới từ testclient" in r.text and "không nằm trong proxy_tin_cay" in r.text
    assert r.headers["cache-control"] == "no-store"
    # Không chuyển hướng ra ngoài sau đăng nhập.
    assert login(c, tiep="https://evil.example").headers["location"] == "/quan-tri"
    # Cookie giả hoặc sửa hạn: không vào được.
    c.cookies.clear()
    c.cookies.set("qt_phien", "9999999999.abc", path="/quan-tri")
    assert c.get("/quan-tri", follow_redirects=False).status_code == 303
    # Đăng xuất.
    login(c)
    out = c.post("/quan-tri/dang-xuat", headers=SAME, follow_redirects=False)
    assert out.status_code == 303
    assert c.get("/quan-tri", follow_redirects=False).status_code == 303


def test_admin_login_secure_cookie_and_rate_limit(make, admin_env):
    c = make()
    https = {**SAME, "X-Forwarded-Proto": "https"}
    r = c.post(
        "/quan-tri/dang-nhap",
        data={"ten": "qt", "mat_khau": "mk"},
        headers=https,
        follow_redirects=False,
    )
    assert "Secure" in r.headers["set-cookie"]
    for _ in range(4):
        login(c, pw="sai")
    assert login(c).status_code == 429  # 5 lần thử mỗi phút, tính cả lần đúng


def test_admin_session_expires():
    from api.admin import SESSION_TTL, AdminSessions

    now = [1000.0]
    s = AdminSessions(clock=lambda: now[0])
    tok = s.issue()
    assert s.valid(tok) and not s.valid(tok + "0") and not s.valid(None)
    assert not AdminSessions().valid(tok)  # khóa khác (khởi động lại server)
    now[0] += SESSION_TTL + 1
    assert not s.valid(tok)


def test_admin_funnel_blocked(make, admin_env):
    c = make()
    login(c)
    # Qua Funnel thì như không có trang này, kể cả khi đã đăng nhập và cả trang đăng nhập.
    funnel = {"Tailscale-Funnel-Request": "?1"}
    for path in ("/quan-tri", "/quan-tri/tim", "/quan-tri/cau-hoi/1", "/quan-tri/dang-nhap"):
        assert c.get(path, headers=funnel).status_code == 404
    assert c.post("/quan-tri/cau-hoi/1/xoa", headers={**funnel, **SAME}).status_code == 404
    assert c.post("/quan-tri/dang-nhap", headers={**funnel, **SAME}).status_code == 404


def test_admin_separate_from_api_basic_auth(make, admin_env, monkeypatch):
    monkeypatch.setenv("API_USER", "u")
    monkeypatch.setenv("API_PASS", "p")
    c = make()
    login(c)
    assert c.get("/quan-tri").status_code == 200
    assert c.get("/api/cay/goc").status_code == 401  # API vẫn cần mật khẩu Basic riêng


def test_admin_review_flow(make, admin_env):
    c = make()
    login(c)
    qid = ask(c, q="<script>alert(1)</script> Hợp đồng là gì?")
    fid = send(c, qid, dung=False, ly_do=["trich_dan_sai"], ghi_chu="<b>sai</b>").json()["id"]
    page = c.get("/quan-tri").text
    assert "<script>alert" not in page and "&lt;script&gt;" in page and "&lt;b&gt;sai" in page
    assert "Trích dẫn sai" in page
    assert f"/quan-tri/cau-hoi/{qid}" in c.get("/quan-tri?ly_do=trich_dan_sai").text
    assert "Không có phản hồi" in c.get("/quan-tri?trang_thai=bo_qua").text

    detail = c.get(f"/quan-tri/cau-hoi/{qid}")
    assert detail.status_code == 200 and "doc_dieu" in detail.text and "Hợp đồng." in detail.text
    assert c.get("/quan-tri/cau-hoi/999").status_code == 404

    url = f"/quan-tri/phan-hoi/{fid}/trang-thai"
    form = {"trang_thai": "da_xem", "quay_lai": f"/quan-tri/cau-hoi/{qid}"}
    # Form gửi từ trang khác, hoặc không rõ nguồn: chặn.
    evil = {"Origin": "https://evil.example"}
    assert c.post(url, data=form, headers=evil).status_code == 403
    assert c.post(url, data=form).status_code == 403
    r = c.post(url, data=form, headers=SAME, follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == f"/quan-tri/cau-hoi/{qid}"
    assert c.users.get_query(qid)["phan_hoi"][0]["trang_thai"] == "da_xem"
    # Không chuyển hướng ra ngoài trang quản trị.
    out = {"trang_thai": "bo_qua", "quay_lai": "https://evil.example/"}
    r = c.post(url, data=out, headers=SAME, follow_redirects=False)
    assert r.headers["location"] == "/quan-tri"
    bad = c.post(url, data={"trang_thai": "xong"}, headers=SAME)
    assert bad.status_code == 422


def test_admin_search_and_delete(make, admin_env):
    c = make()
    login(c)
    keep = ask(c, q="Thừa kế đất đai")
    gone = ask(c, q="Tôi tên Nguyễn Văn A bị sa thải")
    today = datetime.now(UTC).astimezone().date().isoformat()
    page = c.get("/quan-tri/tim", params={"chu": "Nguyễn Văn"}).text
    assert f"/quan-tri/cau-hoi/{gone}" in page and f'/quan-tri/cau-hoi/{keep}"' not in page
    assert c.get("/quan-tri/tim", params={"ngay": "sai"}).status_code == 422
    assert c.get("/quan-tri/tim", params={"ngay": today}).status_code == 200
    r = c.post(f"/quan-tri/cau-hoi/{gone}/xoa", headers=SAME, follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == f"/quan-tri/tim?da_xoa={gone}"
    assert c.users.get_query(gone) is None and c.users.get_query(keep) is not None
    assert c.post(f"/quan-tri/cau-hoi/{gone}/xoa", headers=SAME).status_code == 404


def test_admin_stats(make):
    from agent.llm import pacific_day
    from api.admin import thong_ke

    c = make()
    a, b = ask(c), ask(c, session=S2)
    send(c, a, dung=True)
    send(c, b, session=S2, dung=False, ly_do=["loi_thoi", "khac"])
    send(c, b, session=S2, dung=False, ly_do=["trich_dan_sai"], dieu_id="dieu:r02")
    c.logs.add_usage(pacific_day(), "gemini", "m", 1, 1)
    st = thong_ke(c.users, c.logs)
    assert st["so_cau_hoi"] == 2 and st["so_phan_hoi"] == 3
    assert st["ti_le_dung"] == 0.5 and st["bao_trich_dan_sai"] == 1
    assert dict(st["ly_do"]) == {"loi_thoi": 1, "khac": 1, "trich_dan_sai": 1}
    assert len(st["cau_hoi_theo_ngay"]) == 14 and st["cau_hoi_theo_ngay"][-1][1] == 2
    assert st["gemini_theo_ngay"][-1][1] >= 1  # cộng cả lượt FakeLLM ghi khi trả lời
    assert ("gemini", "m") in {(r[1], r[2]) for r in st["llm_theo_ngay"]}
    mc = st["moi_cau"]
    assert mc["lan_goi_tb"] is not None and mc["p50_ms"] is not None and mc["p95_ms"] >= 0


# ----------------------------------------------------------------- xuất ứng viên eval


def test_export_candidates(make, tmp_path: Path):
    from eval.phan_hoi_eval import export

    c = make()
    qid = ask(c)
    fid = send(c, qid, dung=False, ly_do=["trich_dan_sai"], ghi_chu="sai điều", dieu_id="dieu:r02")
    send(c, qid, dung=True)  # 👍 không xuất
    out = tmp_path / "cache" / "ung_vien.jsonl"
    assert export(c.users, out) == 0  # chưa ai xem
    c.users.set_trang_thai(fid.json()["id"], "da_xem")
    assert export(c.users, out) == 1
    (row,) = [json.loads(line) for line in out.read_text(encoding="utf-8").splitlines()]
    assert row["duyet"] is None and row["cau_hoi"] == "Hợp đồng là gì?"
    assert row["nguon"] == {
        "bo": "phan_hoi",
        "phan_hoi_id": fid.json()["id"],
        "cau_hoi_id": qid,
        "ly_do": ["trich_dan_sai"],
    }
    assert row["_tham_khao"]["dieu_bi_bao_sai"] == "dieu:r02"
    assert row["_tham_khao"]["dieu_da_trich"] == ["dieu:r02"]
    assert {"id", "nhom", "trich_dan_vang", "dieu_ids", "y_chinh", "hanh_vi"} <= row.keys()
