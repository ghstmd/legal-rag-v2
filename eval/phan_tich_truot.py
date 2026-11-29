"""Phân tích điều vàng bị trượt trong một lượt eval agent (không gọi LLM).

Mỗi điều vàng được xếp vào một loại: agent đã đọc, đã thấy mà không đọc, có trong top 20 FTS
mà agent bỏ lỡ, FTS hạng 21–100, 101–200, hoặc FTS không thấy trong top 200. Kèm trần recall
của từng tập (agent đọc, agent thấy, FTS top k, hợp của chúng) để chọn hướng cải thiện.

    python -m eval.phan_tich_truot eval/cache/run-<tên>.jsonl
"""

from __future__ import annotations

import argparse
import json
from collections import Counter, defaultdict
from pathlib import Path
from statistics import mean
from typing import Any

from eval.run_eval import ROOT, load_datasets

LOAI = (
    "da_doc",
    "thay_khong_doc",
    "fts20_agent_bo_lo",
    "fts21_100",
    "fts101_200",
    "fts_khong_thay",
)


def classify(gold: str, read: set[str], seen: set[str], fts_rank: dict[str, int]) -> str:
    k = fts_rank.get(gold)
    if gold in read:
        return "da_doc"
    if gold in seen:
        return "thay_khong_doc"
    if k is not None and k < 20:
        return "fts20_agent_bo_lo"
    if k is not None and k < 100:
        return "fts21_100"
    if k is not None:
        return "fts101_200"
    return "fts_khong_thay"


def analyze(
    questions: list[dict[str, Any]], results: dict[str, dict[str, Any]], fts
) -> dict[str, Any]:
    """`fts(câu hỏi) -> list id` (200 kết quả đầu). Chỉ xét câu có dieu_ids và đã chạy."""
    loai: Counter[str] = Counter()
    theo_nhom: dict[str, Counter[str]] = defaultdict(Counter)
    tran: dict[str, list[float]] = defaultdict(list)
    for q in questions:
        gold = set(q.get("dieu_ids") or [])
        r = results.get(q["id"])
        if not gold or r is None:
            continue
        hits = fts(q["cau_hoi"])
        rank = {h: i for i, h in enumerate(hits)}
        read, seen = set(r.get("da_doc") or []), set(r.get("da_xem") or [])
        for g in gold:
            c = classify(g, read, seen, rank)
            loai[c] += 1
            theo_nhom[q["nhom"]][c] += 1
        sets = {
            "agent_doc": read,
            "agent_thay": seen,
            **{f"fts{k}": set(hits[:k]) for k in (20, 50, 100, 200)},
            "agent_thay+fts20": seen | set(hits[:20]),
            "agent_thay+fts100": seen | set(hits[:100]),
        }
        for name, s in sets.items():
            tran[name].append(len(gold & s) / len(gold))
    n = sum(loai.values())
    return {
        "so_dieu_vang": n,
        "so_cau": len(tran["agent_doc"]),
        "loai": {c: round(loai[c] / n, 4) if n else 0.0 for c in LOAI},
        "theo_nhom": {
            g: {c: round(cc[c] / sum(cc.values()), 4) for c in LOAI}
            for g, cc in sorted(theo_nhom.items())
        },
        "tran_recall": {k: round(mean(v), 4) for k, v in tran.items()},
    }


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawTextHelpFormatter)
    ap.add_argument("run_file", type=Path)
    ap.add_argument("--legal-db", type=Path, default=ROOT / "data" / "legal.db")
    args = ap.parse_args(argv)

    from engine.search import search
    from engine.store import Store

    store = Store(args.legal_db)
    results = {}
    for line in args.run_file.read_text(encoding="utf-8").splitlines():
        if line.strip():
            r = json.loads(line)
            results[r["id"]] = r["ket_qua"]
    out = analyze(load_datasets(), results, lambda q: [h.id for h in search(store, q, limit=200)])
    print(json.dumps(out, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
