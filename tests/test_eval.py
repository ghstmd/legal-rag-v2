"""eval/run_eval.py, judge.py, regress.py, report_page.py (không gọi LLM thật)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from agent.llm import FakeLLM, LLMResponse, ToolCall
from agent.loop import Agent
from engine.graph import Graph
from engine.store import Store
from eval import judge, regress, report_page
from eval import run_eval as re_

Q = [
    {
        "id": "q1",
        "nhom": "don_gian",
        "cau_hoi": "Hợp đồng là gì?",
        "dieu_ids": ["dieu:r02"],
        "hanh_vi": "tra_loi",
        "y_chinh": ["Hợp đồng là sự thỏa thuận giữa các bên."],
        "_bo": "a",
        "duyet": True,
    },
    {
        "id": "q2",
        "nhom": "tu_choi",
        "cau_hoi": "Nấu phở?",
        "dieu_ids": [],
        "hanh_vi": "tu_choi",
        "_bo": "b",
    },
    {
        "id": "q3",
        "nhom": "loi_thoi",
        "cau_hoi": "Phạm vi điều chỉnh?",
        "dieu_ids": ["dieu:r01"],
        "hanh_vi": "tra_loi",
        "can_canh_bao_loi_thoi": True,
        "_bo": "b",
    },
]


def test_load_datasets_and_quick(tmp_path: Path):
    a = tmp_path / "a.jsonl"
    a.write_text("".join(json.dumps({**q, "_bo": None}) + "\n" for q in Q), encoding="utf-8")
    rows = re_.load_datasets([a])
    assert [r["id"] for r in rows] == ["q1", "q2", "q3"] and rows[0]["_bo"] == "a"
    assert [r["id"] for r in re_.load_datasets([a], only_approved=True)] == ["q1"]
    b = tmp_path / "b.jsonl"
    b.write_text(json.dumps(Q[0]) + "\n", encoding="utf-8")
    with pytest.raises(ValueError, match="id trùng"):
        re_.load_datasets([a, b])
    many = [{"id": f"x{i}", "nhom": "a" if i < 30 else "b"} for i in range(100)]
    sub = re_.quick_subset(many, 10)
    assert len(sub) == 10 and sum(r["nhom"] == "a" for r in sub) == 3
    assert sub == re_.quick_subset(many, 10)


def test_run_fts(fixture_db: Path):
    rows = re_.run_fts(Q, Store(fixture_db))
    assert [r["id"] for r in rows] == ["q1", "q3"]  # câu không có dieu_ids bị bỏ
    assert "dieu:r02" in rows[0]["retrieved"]


def _agent(fixture_db: Path) -> Agent:
    def fn(messages, tools):
        q = messages[-1]["content"] if messages[-1]["role"] == "user" else ""
        last = messages[-1]
        if "Nấu phở" in q:
            return LLMResponse(
                text='{"loai": "tu_choi", "y": [{"noi_dung": "Ngoài phạm vi.", "chung": true}]}'
            )
        if last["role"] == "user":
            target = "dieu:r02" if "Hợp đồng" in q else "dieu:r01"
            return LLMResponse(tool_calls=[ToolCall("c", "doc_dieu", {"ids": [target]})])
        target = json.loads(last["content"])["dieu"][0]["id"]
        return LLMResponse(
            text=json.dumps({"y": [{"noi_dung": "Nội dung.", "trich_dan": [target]}]})
        )

    store = Store(fixture_db)
    return Agent(store, Graph.load(store), FakeLLM(fn=fn))


def test_run_agent_resumes_and_scores(fixture_db: Path, tmp_path: Path):
    agent = _agent(fixture_db)
    run_file = tmp_path / "run.jsonl"
    done, finished = re_.run_agent(Q, agent, run_file, max_new=2, log=lambda *_: None)
    assert len(done) == 2 and not finished
    done, finished = re_.run_agent(Q, agent, run_file, max_new=None, log=lambda *_: None)
    assert finished and set(done) == {"q1", "q2", "q3"}
    assert len(run_file.read_text(encoding="utf-8").splitlines()) == 3
    rows = [re_.row_metrics(q, done[q["id"]]) for q in Q]
    assert rows[0]["cited"] == ["dieu:r02"] and rows[1]["hanh_vi"] == "tu_choi"
    assert re_.stale_warning_rate(Q, done) == 1.0  # r01 lỗi thời → có cảnh báo
    path = re_.write_report("agent", rows, Q, {"model": "fake-1"}, tmp_path, name="r")
    rep = json.loads(path.read_text(encoding="utf-8"))
    assert rep["chi_so"]["tong"]["hanh_vi_dung"] == 1.0
    assert rep["chi_so"]["tong"]["trich_dan_precision"] == 1.0
    assert rep["so_cau_da_duyet"] == 1 and rep["bo_eval"] == {"a": 1, "b": 2}
    # Hai lượt cùng ngày, cùng commit nhưng khác tên lượt thì không ghi đè lên nhau.
    p1 = re_.write_report("agent-quick", rows, Q, {}, tmp_path, tag="v2-sach")
    p2 = re_.write_report("agent-quick", rows, Q, {}, tmp_path, tag="v3-cong-khai")
    assert p1 != p2 and p1.name.endswith("-v2-sach-agent-quick.json") and p2.exists()


def test_run_agent_stops_on_llm_error(tmp_path: Path):
    class Broken:
        def answer(self, q):
            return {"loai": "tra_loi", "y": [], "loi": "loi_llm: khóa bị từ chối (HTTP 401)"}

    run_file = tmp_path / "run.jsonl"
    logs: list[str] = []
    done, finished = re_.run_agent(Q, Broken(), run_file, None, log=logs.append)
    assert done == {} and not finished and "dừng ở q1" in logs[-1]
    assert run_file.read_text(encoding="utf-8") == ""  # không ghi câu lỗi


def test_run_agent_retries_overload(tmp_path: Path):
    ok = {"loai": "tu_choi", "y": [], "thong_ke": {"llm_calls": 1, "ms": 5}}
    script = [{"loai": "tra_loi", "y": [], "loi": "qua_tai: HTTP 503"}] * 2 + [ok] * 2

    class Flaky:
        def answer(self, q):
            return script.pop(0)

    waits: list[float] = []
    run_file = tmp_path / "run.jsonl"
    done, finished = re_.run_agent(
        Q[:2], Flaky(), run_file, None, log=lambda *_: None, sleep=waits.append
    )
    assert finished and set(done) == {"q1", "q2"} and waits == [30.0, 60.0]
    always = [{"loai": "tra_loi", "y": [], "loi": "qua_tai: HTTP 503"}] * 10

    class Down:
        def answer(self, q):
            return always.pop(0)

    done, finished = re_.run_agent(
        Q, Down(), tmp_path / "r2.jsonl", None, log=lambda *_: None, sleep=lambda s: None
    )
    assert done == {} and not finished and len(always) == 6  # 1 lần đầu + 3 lần thử lại


def test_chot_writes_partial_report(fixture_db: Path, tmp_path: Path, monkeypatch):
    ds = tmp_path / "ds.jsonl"
    ds.write_text("".join(json.dumps({**q, "_bo": None}) + "\n" for q in Q), encoding="utf-8")
    agent = _agent(fixture_db)
    monkeypatch.setattr(re_, "CACHE", tmp_path)
    monkeypatch.setattr("agent.loop.build_agent", lambda *a, **k: agent)
    run_file = tmp_path / f"run-{re_.run_name(agent)}.jsonl"
    re_.run_agent(Q, agent, run_file, max_new=2, log=lambda *_: None)
    cfg = tmp_path / "config.toml"
    cfg.write_text(f'[paths]\nlegal_db = "{fixture_db}"\nlogs_db = "{tmp_path / "logs.db"}"\n')
    out = tmp_path / "out"
    args = ["--che-do", "agent", "--chot", "--dataset", str(ds), "--config", str(cfg)]
    assert re_.main([*args, "--out-dir", str(out)]) == 0
    rep = json.loads(next(out.glob("*.json")).read_text(encoding="utf-8"))
    assert rep["so_cau"] == 2 and rep["chua_chay"]["theo_nhom"] == {"loi_thoi": 1}
    assert len(run_file.read_text(encoding="utf-8").splitlines()) == 2  # không chạy câu mới
    md = report_page.render(report_page.latest_reports(out))
    assert "chưa chạy 1 câu (loi_thoi 1)" in md


def test_latency_excludes_rate_limit_wait():
    q = {"id": "x", "nhom": "a", "dieu_ids": [], "hanh_vi": "tra_loi"}
    res = {"loai": "tra_loi", "y": [], "thong_ke": {"ms": 95000, "cho_gioi_han_ms": 90000}}
    row = re_.row_metrics(q, res)
    assert row["ms"] == 5000 and row["ms_tong"] == 95000
    old = re_.row_metrics(q, {"loai": "tra_loi", "y": [], "thong_ke": {"ms": 7000}})
    assert old["ms"] == 7000  # lượt chạy cũ chưa ghi thời gian chờ
    tong = re_.summarize([row, {**row, "ms": 3000, "ms_tong": 3000, "cho_ms": 0}])["tong"]
    assert tong["p95_ms"] < 6000 and tong["p95_ms_gom_cho"] > 90000
    assert tong["so_cau_cho_gioi_han"] == 1


def test_judge_one_and_agreement():
    good = FakeLLM([LLMResponse(text='{"dat": [true, false], "giai_thich": "thiếu ý 2"}')])
    j = judge.judge_one(good, "q", "a", ["ý 1", "ý 2"])
    assert j["diem"] == 0.5 and j["dat"] == [True, False]
    bad = FakeLLM([LLMResponse(text='{"dat": [true]}')])
    assert judge.judge_one(bad, "q", "a", ["ý 1", "ý 2"]) is None
    assert judge.agreement({"a": 1.0, "b": 0.0}, {"a": 0.9, "b": 1.0}) == {
        "so_cau": 2,
        "dong_y": 0.5,
        "sai_lech_tb": 0.55,
        "diem_doi_chieu_tb": 0.5,
        "diem_model_tb": 0.95,
    }
    marks = judge.agreement(
        {"a": 0.5}, {"a": 1.0}, ref_marks={"a": [True, False]}, machine_marks={"a": [True, True]}
    )
    assert marks["so_y"] == 2 and marks["dong_y_theo_y"] == 0.5


def test_judge_sample_is_stratified_and_stable():
    group = {f"q{i:03d}": ("a" if i < 80 else "b") for i in range(100)}
    picked = judge.pick_sample(list(group), group, 10)
    assert len(picked) == 10 and sum(group[i] == "b" for i in picked) == 5  # chia đều theo nhóm
    assert judge.pick_sample(list(reversed(group)), group, 10) == picked


def test_regress_compare():
    base = {
        "chi_so": {
            "tong": {"recall@20": 0.6, "p95_ms": 1000},
            "theo_nhom": {
                "a": {"so_cau": 30, "recall@20": 0.5, "p95_ms": 10},
                "nho": {"so_cau": 6, "recall@20": 0.9},
            },
        }
    }
    new = {
        "chi_so": {
            "tong": {"recall@20": 0.58, "p95_ms": 1300},
            "theo_nhom": {
                "a": {"so_cau": 30, "recall@20": 0.4, "p95_ms": 99},
                "nho": {"so_cau": 6, "recall@20": 0.1},
            },
        }
    }
    bad = regress.compare(new, base, {"recall@20": 0.03, "p95_ms": 0.25})
    # Nhóm nhỏ ("nho") và độ trễ theo nhóm không xét.
    assert {(b["pham_vi"], b["chi_so"]) for b in bad} == {("tong", "p95_ms"), ("a", "recall@20")}


def test_regress_group_tolerance_scales_with_size():
    def rep(tong: float, nhom: float) -> dict:
        return {
            "chi_so": {
                "tong": {"so_cau": 60, "hanh_vi_dung": tong},
                "theo_nhom": {"g": {"so_cau": 24, "hanh_vi_dung": nhom}},
            }
        }

    tol = {"hanh_vi_dung": 0.035}  # nhóm 24/60 câu: 0,035 · sqrt(60/24) ≈ 0,055
    assert regress.compare(rep(0.95, 1 - 1 / 24), rep(0.95, 1.0), tol) == []  # đổi 1 câu
    bad = regress.compare(rep(0.95, 1 - 2 / 24), rep(0.95, 1.0), tol)
    assert [(b["pham_vi"], b["dung_sai"]) for b in bad] == [("g", 0.0553)]


def test_report_page(tmp_path: Path):
    r = {
        "che_do": "fts",
        "ngay": "2026-07-21T00:00:00+00:00",
        "commit": "abc",
        "so_cau": 2,
        "so_cau_da_duyet": 1,
        "chi_so": {
            "tong": {"so_cau": 2, "recall@20": 0.5},
            "theo_nhom": {"don_gian": {"so_cau": 2, "recall@20": 0.5}},
        },
    }
    (tmp_path / "x.json").write_text(json.dumps(r), encoding="utf-8")
    (tmp_path / "build-2026-07-21.json").write_text("{}", encoding="utf-8")
    (tmp_path / "baseline-fts.json").write_text(json.dumps({**r, "commit": "cu"}), encoding="utf-8")
    latest = report_page.latest_reports(tmp_path)
    assert latest["fts"]["_file"] == "x.json"
    md = report_page.render(latest)
    assert "## fts" in md and "| **tổng** | 2 | 0.500 |" in md


def test_phan_tich_truot():
    from eval import phan_tich_truot as pt

    qs = [
        {"id": "a", "nhom": "x", "cau_hoi": "?", "dieu_ids": ["d1", "d2", "d3", "d4"]},
        {"id": "b", "nhom": "x", "cau_hoi": "?", "dieu_ids": []},
    ]
    res = {"a": {"da_doc": ["d1"], "da_xem": ["d1", "d2"]}, "b": {}}
    hits = [f"z{i}" for i in range(30)] + ["d3"]  # d3 ở hạng 30, d4 không có
    out = pt.analyze(qs, res, lambda q: hits)
    assert out["so_dieu_vang"] == 4 and out["so_cau"] == 1
    assert out["loai"]["da_doc"] == 0.25 and out["loai"]["fts21_100"] == 0.25
    assert out["loai"]["fts_khong_thay"] == 0.25
    assert out["tran_recall"]["agent_thay"] == 0.5 and out["tran_recall"]["fts100"] == 0.25


def test_run_name_and_report_mark_retrieval_config(fixture_db: Path):
    from agent.policies import AgentConfig

    agent = _agent(fixture_db)
    agent.cfg = AgentConfig(doc_kem=0)
    base = re_.run_name(agent)
    assert "dockem" not in base and re_.xep_lai_info(agent) is None
    agent.cfg = AgentConfig(doc_kem=3, xep_lai_top=100)
    assert re_.run_name(agent) == base + "-dockem3"  # không có embedder: không xếp lại

    class Emb:
        model, so_loi = "bge-m3", 2

    agent.embed = Emb()
    assert re_.run_name(agent) == base + "-dockem3-xeplai100"
    info = re_.xep_lai_info(agent)
    assert info == {"model": "bge-m3", "top": 100, "so_loi": 2}
    r = {"doc_kem": 3, "xep_lai": info}
    assert report_page._retrieval(r) == (
        "đọc kèm 3, xếp lại top 100 theo nghĩa (`bge-m3`, 2 lần embedding lỗi)"
    )


def test_reviewed_subset_gets_own_report_mode(fixture_db: Path, tmp_path: Path):
    ds = tmp_path / "ds.jsonl"
    ds.write_text("".join(json.dumps(q) + "\n" for q in Q), encoding="utf-8")
    cfg = tmp_path / "config.toml"
    cfg.write_text(f'[paths]\nlegal_db = "{fixture_db}"\nlogs_db = "{tmp_path / "logs.db"}"\n')
    out = tmp_path / "out"
    args = ["--che-do", "fts", "--dataset", str(ds), "--config", str(cfg), "--out-dir", str(out)]
    assert re_.main(args) == 0
    assert re_.main([*args, "--chi-da-duyet"]) == 0
    reports = report_page.latest_reports(out)
    assert set(reports) == {"fts", "fts-da-duyet"}  # tập đã duyệt không thay bộ đầy đủ
    assert reports["fts-da-duyet"]["so_cau"] < reports["fts"]["so_cau"]


def test_demo_runs_questions_over_sse():
    import httpx

    from eval import demo

    def handler(req: httpx.Request) -> httpx.Response:
        q = json.loads(req.content)["cau_hoi"]
        loai = "tu_choi" if "vàng" in q else "tra_loi"
        end = {
            "loai": loai,
            "markdown": "…",
            "trich_dan": [{"id": "dieu:x"}] if loai == "tra_loi" else [],
            "thong_ke": {"cho_gioi_han_ms": 0},
        }
        body = 'event: token\ndata: {"text": "…"}\n\n' + (
            f"event: ket_thuc\ndata: {json.dumps(end)}\n\n"
        )
        return httpx.Response(200, text=body, headers={"content-type": "text/event-stream"})

    demos = [
        {"id": "a", "nhom": "x", "hanh_vi": "tra_loi", "cau_hoi": "Hỏi?", "truoc": ["Trước?"]},
        {"id": "b", "nhom": "x", "hanh_vi": "tra_loi", "cau_hoi": "Giá vàng?"},
    ]
    client = httpx.Client(base_url="http://x", transport=httpx.MockTransport(handler))
    pauses: list[float] = []
    rows = demo.run(demos, client, pause=5, sleep=pauses.append, log=lambda *_: None)
    assert [r["dat"] for r in rows] == [True, False] and pauses == [5]
    out = demo.summary(rows)
    assert out["so_cau"] == 2 and out["dat"] == 1 and out["so_cau_cho_gioi_han"] == 0


def test_run_name_marks_disabled_tools(fixture_db: Path):
    from agent.policies import AgentConfig

    agent = _agent(fixture_db)
    agent.cfg = AgentConfig(doc_kem=0)
    base = re_.run_name(agent)
    agent.cfg = AgentConfig(doc_kem=0, tat_tool=("mo_van_ban_goc",))
    assert re_.run_name(agent) == base + "-tat-mo_van_ban_goc"
