"""agent/tools.py: 11 tool trên fixture."""

from __future__ import annotations

from pathlib import Path

import pytest

from agent.llm import FakeLLM, LLMResponse
from agent.policies import AgentConfig, Budget
from agent.tools import TOOLS, AgentState, ToolContext, run_tool, tool_specs
from engine.graph import Graph
from engine.store import Store


@pytest.fixture(scope="module")
def base(fixture_db: Path):
    store = Store(fixture_db)
    return store, Graph.load(store)


def _make_ctx(base, **kw) -> ToolContext:
    store, graph = base
    cfg = AgentConfig(**kw)
    return ToolContext(store, graph, cfg, AgentState(Budget.from_config(cfg)))


@pytest.fixture
def ctx(base) -> ToolContext:
    return _make_ctx(base, doc_kem=0)  # đọc kèm có test riêng


def test_eleven_tools():
    assert list(TOOLS) == [
        "tim_kiem",
        "duyet_cay",
        "doc_dieu",
        "lien_quan",
        "van_ban",
        "mo_van_ban_goc",
        "doc_van_ban",
        "tra_cuu_web",
        "hoi_lai",
        "tinh_ngay",
        "chuyen_gia",
    ]
    for spec in tool_specs():
        assert spec.parameters["type"] == "object" and spec.description


def test_tim_kiem_and_seen(ctx: ToolContext):
    res, _ = run_tool(ctx, "tim_kiem", {"query": "giải thích từ ngữ hợp đồng"})
    assert res["ket_qua"][0]["id"] == "dieu:r02"
    assert "dieu:r02" in ctx.state.seen and not ctx.state.read_ids


def test_tim_kiem_compact_and_nudge(ctx: ToolContext):
    q = {"query": "giải thích từ ngữ hợp đồng"}
    first, _ = run_tool(ctx, "tim_kiem", q)
    top = first["ket_qua"][0]
    assert "duong_dan" not in top and top["thuoc"] and "Điều" not in top["thuoc"]
    again, _ = run_tool(ctx, "tim_kiem", q)
    assert again["ket_qua"][0] == {"id": top["id"], "ten": top["ten"], "da_co": True}
    assert "goi_y" not in again
    third, _ = run_tool(ctx, "tim_kiem", q)
    assert "doc_dieu" in third["goi_y"]  # 3 lần tìm mà chưa đọc
    run_tool(ctx, "doc_dieu", {"ids": [top["id"]]})
    assert ctx.state.searches_since_read == 0
    assert "goi_y" not in run_tool(ctx, "tim_kiem", q)[0]


def test_tim_kiem_reads_along(base):
    c = _make_ctx(base, doc_kem=2, max_chars_doc_kem=30)
    res, _ = run_tool(c, "tim_kiem", {"query": "giải thích từ ngữ hợp đồng"})
    kem = res["doc_kem"]
    assert [k["id"] for k in kem] == [h["id"] for h in res["ket_qua"][:2]]
    assert set(c.state.read_ids) == {k["id"] for k in kem} and "ghi_chu" in res
    assert any(k.get("rut_gon") for k in kem)
    assert all(("còn" in k["noi_dung"]) == bool(k.get("rut_gon")) for k in kem)
    top = res["ket_qua"][0]
    assert top["da_doc"] and "doan_trich" not in top and top["thuoc"]
    # lần tìm sau: điều đã đọc không đọc lại, đọc tiếp kết quả kế
    again, _ = run_tool(c, "tim_kiem", {"query": "giải thích từ ngữ hợp đồng"})
    assert not {k["id"] for k in again.get("doc_kem", [])} & {k["id"] for k in kem}
    assert len(c.state.evidence[kem[0]["id"]]) > 30  # bằng chứng giữ đủ nội dung


def test_duyet_cay(ctx: ToolContext):
    root, _ = run_tool(ctx, "duyet_cay", {})
    assert [c["id"] for c in root["con"]] == ["cd:1", "cd:2"]
    sub, _ = run_tool(ctx, "duyet_cay", {"node_id": "cd:1"})
    assert sub["con"][0]["tom_tat"].startswith("Quy định về giao kết")
    assert sub["duong_dan"] == "Dân sự"
    bad, _ = run_tool(ctx, "duyet_cay", {"node_id": "khong_co"})
    assert "loi" in bad


def test_doc_dieu(ctx: ToolContext):
    res, _ = run_tool(ctx, "doc_dieu", {"ids": ["dieu:r01", "Điều 1.1.LQ.2", "khong_co"]})
    ids = [d["id"] for d in res["dieu"]]
    assert ids == ["dieu:r01", "dieu:r02"]
    assert res["khong_tim_thay"] == ["khong_co"]
    r01 = res["dieu"][0]
    assert r01["van_ban_nguon"][0]["so_hieu"] == "10/2020/QH14"
    assert r01["loi_thoi"]["muc"] == "manh"
    assert {d["id"] for d in r01["dieu_lien_quan"]} == {"dieu:r02", "dieu:r04", "dieu:r08"}
    assert r01["dieu_van_ban_lien_quan"][0]["id"] == "vb:800"
    assert set(ctx.state.read_ids) == {"dieu:r01", "dieu:r02"}


def test_lien_quan_and_van_ban(ctx: ToolContext):
    rel, _ = run_tool(ctx, "lien_quan", {"id": "vb:100", "loai_canh": ["THAY_THE"]})
    assert [(r["id"], r["huong"]) for r in rel["lien_quan"]] == [("vb:1100", "vao")]
    vb, _ = run_tool(ctx, "van_ban", {"so_hieu_hoac_id": "10/2020/QH14"})
    doc = vb["van_ban"][0]
    assert doc["id"] == "vb:100" and doc["co_toan_van"] and doc["so_dieu_phap_dien"] == 3
    assert {(x["id"], x["loai_canh"]) for x in doc["bi_tac_dong_boi"]} == {
        ("vb:200", "SUA_DOI"),
        ("vb:1100", "THAY_THE"),
    }
    near, _ = run_tool(ctx, "van_ban", {"so_hieu_hoac_id": "luật thử nghiệm pháp luật"})
    assert "vb:100" in [x["id"] for x in near["khop_gan_dung"]]


def test_doc_van_ban_and_ui(ctx: ToolContext):
    events = []
    ctx.emit = lambda name, data: events.append((name, data))
    res, _ = run_tool(ctx, "doc_van_ban", {"doc_id": "vb:100", "dieu": "2"})
    assert res["cach_lay"] == "theo_dieu" and res["doan"].startswith("Điều 2. Hợp đồng thử nghiệm")
    assert ctx.state.read_ids["vb:100"] == "van_ban"
    kw, _ = run_tool(ctx, "doc_van_ban", {"doc_id": "vb:1100", "tu_khoa": "thay thế"})
    assert kw["cach_lay"] == "theo_tu_khoa" and "thay thế" in kw["doan"]
    ui, _ = run_tool(ctx, "mo_van_ban_goc", {"doc_id": "vb:100", "dieu": "2"})
    assert ui == {"da_mo": True} and events == [
        ("ui", {"loai": "mo_van_ban", "doc_id": "vb:100", "dieu": "2"})
    ]


def test_tinh_ngay_hoi_lai_web(ctx: ToolContext):
    r, _ = run_tool(ctx, "tinh_ngay", {"ngay": "31/01/2026", "so_luong": 1, "don_vi": "thang"})
    assert r == {"ket_qua": "28/02/2026", "thu": "thứ Bảy"}
    r, _ = run_tool(ctx, "tinh_ngay", {"ngay": "2026-03-01", "so_luong": 90, "phep": "tru"})
    assert r["ket_qua"] == "01/12/2025"
    assert "loi" in run_tool(ctx, "tinh_ngay", {"ngay": "hôm qua", "so_luong": 1})[0]
    run_tool(ctx, "hoi_lai", {"cau_hoi": "Bạn ký hợp đồng loại nào?", "lua_chon": ["có thời hạn"]})
    assert ctx.state.clarify == {
        "cau_hoi": "Bạn ký hợp đồng loại nào?",
        "lua_chon": ["có thời hạn"],
    }
    assert "loi" in run_tool(ctx, "tra_cuu_web", {"query": "x"})[0]  # chưa bật web
    assert "loi" in run_tool(ctx, "khong_co_tool", {})[0]
    assert "loi" in run_tool(ctx, "tinh_ngay", {"ngay": "01/01/2026"})[0]  # thiếu tham số


def test_web_grounding_quota_is_tool_error(ctx: ToolContext, monkeypatch):
    from agent.llm import QuotaExceeded
    from agent.web import WebSearch

    class QuotaGemini:
        model = "g"

        def grounded_search(self, q):
            raise QuotaExceeded("429")

    monkeypatch.setenv("GEMINI_API_KEY", "k")
    monkeypatch.delenv("TAVILY_API_KEY", raising=False)
    ctx.web = WebSearch({}, gemini=QuotaGemini())
    res, _ = run_tool(ctx, "tra_cuu_web", {"query": "luật mới"})
    assert "Gemini lỗi" in res["loi"]  # không ném lỗi ra vòng lặp agent


def test_chuyen_gia(ctx: ToolContext):
    assert "loi" in run_tool(ctx, "chuyen_gia", {"tinh_huong": "x"})[0]  # chưa có model
    ctx.expert = FakeLLM([LLMResponse(text="Phân tích [dieu:r02]", tokens_in=50)])
    assert "chưa có bằng chứng" in run_tool(ctx, "chuyen_gia", {"tinh_huong": "x"})[0]["loi"]
    run_tool(ctx, "doc_dieu", {"ids": ["dieu:r02"]})
    res, _ = run_tool(ctx, "chuyen_gia", {"tinh_huong": "Hợp đồng là gì?"})
    assert res["phan_tich"].startswith("Phân tích") and res["bang_chung"] == ["dieu:r02"]
    prompt = ctx.expert.calls[0][1]["content"]
    assert '<bang_chung id="dieu:r02">' in prompt
    assert ctx.state.budget.used_calls == 1
    assert "đã gọi chuyên gia" in run_tool(ctx, "chuyen_gia", {"tinh_huong": "lần 2"})[0]["loi"]
