"""Chỉ số eval: truy xuất, trích dẫn, hành vi, vận hành. Hàm thuần, không đụng I/O."""

from __future__ import annotations

import math
from collections import defaultdict
from collections.abc import Iterable, Sequence
from typing import Any


def recall_at_k(retrieved: Sequence[str], gold: Iterable[str], k: int) -> float | None:
    """Tỷ lệ id vàng có trong k kết quả đầu. None nếu câu không có id vàng."""
    g = set(gold)
    if not g:
        return None
    return len(g & set(retrieved[:k])) / len(g)


def mrr(retrieved: Sequence[str], gold: Iterable[str]) -> float | None:
    """1 / hạng của id vàng đầu tiên; 0 nếu không có. None nếu câu không có id vàng."""
    g = set(gold)
    if not g:
        return None
    for i, r in enumerate(retrieved, 1):
        if r in g:
            return 1.0 / i
    return 0.0


def citation_pr(cited: Iterable[str], gold: Iterable[str]) -> tuple[float | None, float | None]:
    """(precision, recall) của id được trích so với id vàng.

    Precision None khi không trích gì; recall None khi không có id vàng."""
    c, g = set(cited), set(gold)
    p = len(c & g) / len(c) if c else None
    r = len(c & g) / len(g) if g else None
    return p, r


def percentile(values: Sequence[float], q: float) -> float | None:
    """Phân vị q (0–100), nội suy tuyến tính. None nếu rỗng."""
    if not values:
        return None
    xs = sorted(values)
    pos = (len(xs) - 1) * q / 100
    lo, hi = math.floor(pos), math.ceil(pos)
    if lo == hi:
        return xs[lo]
    return xs[lo] + (xs[hi] - xs[lo]) * (pos - lo)


def mean(values: Iterable[float | None]) -> float | None:
    xs = [v for v in values if v is not None]
    return sum(xs) / len(xs) if xs else None


def _r(x: float | None, nd: int = 4) -> float | None:
    return round(x, nd) if x is not None else None


def summarize(rows: list[dict[str, Any]], ks: Sequence[int] = (5, 20)) -> dict[str, Any]:
    """Gộp chỉ số theo toàn bộ và theo nhóm.

    Mỗi row có thể có: nhom, gold (dieu_ids), retrieved (danh sách id theo thứ tự), cited,
    hanh_vi_vang, hanh_vi, ms (không gồm chờ giới hạn lượt), ms_tong, cho_ms, steps, llm_calls,
    judge (0–1), error, co_bang (câu trả lời có bảng), can_bang (câu eval cần bảng).
    """

    def block(rs: list[dict[str, Any]]) -> dict[str, Any]:
        out: dict[str, Any] = {"so_cau": len(rs)}
        with_gold = [r for r in rs if r.get("gold")]
        if with_gold and any("retrieved" in r for r in with_gold):
            for k in ks:
                out[f"recall@{k}"] = _r(
                    mean(recall_at_k(r.get("retrieved", []), r["gold"], k) for r in with_gold)
                )
            out["mrr"] = _r(mean(mrr(r.get("retrieved", []), r["gold"]) for r in with_gold))
        if any("cited" in r for r in rs):
            prs = [
                citation_pr(r.get("cited", []), r.get("gold", []))
                for r in with_gold
                if "cited" in r
            ]
            out["trich_dan_precision"] = _r(mean(p for p, _ in prs))
            out["trich_dan_recall"] = _r(mean(rc for _, rc in prs))
        beh = [r for r in rs if r.get("hanh_vi_vang") and "hanh_vi" in r]
        if beh:
            out["hanh_vi_dung"] = _r(sum(r["hanh_vi"] == r["hanh_vi_vang"] for r in beh) / len(beh))
        tables = [r for r in rs if "co_bang" in r and r.get("hanh_vi") == "tra_loi"]
        if any(r.get("can_bang") for r in tables):
            need = [r["co_bang"] for r in tables if r.get("can_bang")]
            out["co_bang"] = _r(sum(need) / len(need))
        rest = [r["co_bang"] for r in tables if not r.get("can_bang")]
        if rest:
            out["bang_thua"] = _r(sum(rest) / len(rest))  # có bảng khi không cần
        judged = [r["judge"] for r in rs if r.get("judge") is not None]
        if judged:
            out["y_chinh_dung"] = _r(mean(judged))
            out["so_cau_cham"] = len(judged)
        ms = [r["ms"] for r in rs if r.get("ms") is not None]
        if ms:
            out["p50_ms"] = _r(percentile(ms, 50), 0)
            out["p95_ms"] = _r(percentile(ms, 95), 0)
        waits = [r["cho_ms"] for r in rs if r.get("cho_ms") is not None]
        if waits:
            total = [r["ms_tong"] for r in rs if r.get("ms_tong") is not None]
            out["p95_ms_gom_cho"] = _r(percentile(total, 95), 0)
            out["so_cau_cho_gioi_han"] = sum(1 for w in waits if w > 0)
        steps = [r["steps"] for r in rs if r.get("steps") is not None]
        if steps:
            out["so_buoc_tb"] = _r(mean(steps), 2)
        calls = [r["llm_calls"] for r in rs if r.get("llm_calls") is not None]
        if calls:
            out["llm_calls_tb"] = _r(mean(calls), 2)
        errs = sum(1 for r in rs if r.get("error"))
        if errs:
            out["loi"] = errs
        return out

    groups: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for r in rows:
        groups[r.get("nhom") or "?"].append(r)
    return {"tong": block(rows), "theo_nhom": {g: block(rs) for g, rs in sorted(groups.items())}}
