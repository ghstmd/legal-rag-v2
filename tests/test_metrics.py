"""eval/metrics.py."""

from __future__ import annotations

from eval.metrics import citation_pr, mrr, percentile, recall_at_k, summarize


def test_retrieval_metrics():
    assert recall_at_k(["a", "x", "b"], ["a", "b"], 2) == 0.5
    assert recall_at_k(["a"], [], 5) is None
    assert mrr(["x", "y", "b"], ["b"]) == 1 / 3
    assert mrr(["x"], ["b"]) == 0.0


def test_citation_and_percentile():
    assert citation_pr(["a", "x"], ["a", "b"]) == (0.5, 0.5)
    assert citation_pr([], ["a"]) == (None, 0.0)
    assert percentile([1, 2, 3, 4], 50) == 2.5
    assert percentile([], 95) is None


def test_summarize_by_group():
    rows = [
        {
            "nhom": "a",
            "gold": ["1"],
            "retrieved": ["1"],
            "cited": ["1"],
            "hanh_vi_vang": "tra_loi",
            "hanh_vi": "tra_loi",
            "ms": 100,
            "steps": 2,
            "llm_calls": 3,
            "judge": 1.0,
        },
        {
            "nhom": "b",
            "gold": ["2"],
            "retrieved": ["x", "2"],
            "cited": [],
            "hanh_vi_vang": "tra_loi",
            "hanh_vi": "tu_choi",
            "ms": 300,
            "steps": 4,
            "llm_calls": 5,
            "error": "x",
        },
    ]
    m = summarize(rows)
    t = m["tong"]
    assert t["so_cau"] == 2 and t["recall@5"] == 1.0 and t["mrr"] == 0.75
    assert t["hanh_vi_dung"] == 0.5 and t["p50_ms"] == 200 and t["loi"] == 1
    assert t["y_chinh_dung"] == 1.0 and t["so_cau_cham"] == 1
    assert m["theo_nhom"]["b"]["recall@5"] == 1.0 and m["theo_nhom"]["b"]["mrr"] == 0.5


def test_table_metrics():
    from eval.metrics import summarize

    rows = [
        {"nhom": "so_sanh", "hanh_vi": "tra_loi", "co_bang": True, "can_bang": True},
        {"nhom": "so_sanh", "hanh_vi": "tra_loi", "co_bang": False, "can_bang": True},
        {"nhom": "don_gian", "hanh_vi": "tra_loi", "co_bang": True, "can_bang": False},
        {"nhom": "don_gian", "hanh_vi": "tra_loi", "co_bang": False, "can_bang": False},
        {"nhom": "don_gian", "hanh_vi": "tra_loi", "co_bang": False, "can_bang": False},
        {"nhom": "don_gian", "hanh_vi": "hoi_lai", "co_bang": False, "can_bang": False},
    ]
    t = summarize(rows)["tong"]
    assert t["co_bang"] == 0.5 and t["bang_thua"] == 0.3333
    assert "co_bang" not in summarize(rows[2:])["tong"]  # không có câu cần bảng
