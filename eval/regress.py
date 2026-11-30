"""Cổng chặn hồi quy: không chỉ số chính nào được tụt quá mức cho phép so với baseline.

    python -m eval.regress eval/reports/<mới>.json --baseline eval/reports/baseline-agent-quick.json

Mức cho phép đọc từ config.toml [eval.dung_sai]; chốt lại sau khi có baseline (cổng G2).
Baseline hiện tại: prompt he_thong_v2, gemini-3.5-flash-lite, commit e133668, đọc kèm 3,
xếp lại top 100 FTS theo nghĩa (bge-m3). Baseline trước (552bd36, chưa đọc kèm, chưa xếp lại)
ghi trong docs/bao_cao_ky_thuat.md.
Mã thoát 1 nếu có chỉ số tụt quá mức.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

# Chỉ số càng cao càng tốt; độ trễ thì ngược lại (dung sai tính theo tỷ lệ).
HIGHER_IS_BETTER = (
    "recall@5",
    "recall@20",
    "mrr",
    "trich_dan_precision",
    "trich_dan_recall",
    "hanh_vi_dung",
    "y_chinh_dung",
)
DEFAULT_TOL = {
    "recall@5": 0.03,
    "recall@20": 0.03,
    "mrr": 0.03,
    "trich_dan_precision": 0.03,
    "trich_dan_recall": 0.05,
    "hanh_vi_dung": 0.05,
    "y_chinh_dung": 0.05,
    "p95_ms": 0.25,
}


MIN_GROUP = 20  # nhóm nhỏ hơn thì dao động quá lớn, chỉ so ở mức tổng
TOTAL_ONLY = ("p50_ms", "p95_ms")


def compare(
    new: dict[str, Any], base: dict[str, Any], tol: dict[str, float], min_group: int = MIN_GROUP
) -> list[dict[str, Any]]:
    """Các chỉ số tụt quá mức: ở mức tổng, và ở từng nhóm có ít nhất min_group câu."""
    out = []
    blocks = [("tong", new["chi_so"]["tong"], base["chi_so"]["tong"])]
    for g, b in base["chi_so"].get("theo_nhom", {}).items():
        n = new["chi_so"].get("theo_nhom", {}).get(g)
        if n and min(n.get("so_cau", 0), b.get("so_cau", 0)) >= min_group:
            blocks.append((g, n, b))
    for name, n, b in blocks:
        for k, t in tol.items():
            if name != "tong" and k in TOTAL_ONLY:
                continue
            if k not in n or k not in b or n[k] is None or b[k] is None:
                continue
            if k in HIGHER_IS_BETTER:
                drop = b[k] - n[k]
                bad = drop > t
            else:  # độ trễ: tăng quá t (tỷ lệ)
                drop = (n[k] - b[k]) / b[k] if b[k] else 0
                bad = drop > t
            if bad:
                out.append(
                    {"pham_vi": name, "chi_so": k, "baseline": b[k], "moi": n[k], "dung_sai": t}
                )
    return out


def main(argv: list[str] | None = None) -> int:
    from agent.loop import load_config

    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawTextHelpFormatter)
    ap.add_argument("report", type=Path)
    ap.add_argument("--baseline", type=Path, required=True)
    args = ap.parse_args(argv)
    tol = {**DEFAULT_TOL, **load_config().get("eval", {}).get("dung_sai", {})}
    new = json.loads(args.report.read_text(encoding="utf-8"))
    base = json.loads(args.baseline.read_text(encoding="utf-8"))
    if new.get("che_do") != base.get("che_do"):
        print(f"khác chế độ: {new.get('che_do')} và {base.get('che_do')}", file=sys.stderr)
        return 2
    bad = compare(new, base, tol)
    for b in bad:
        print(
            f"TỤT {b['pham_vi']}.{b['chi_so']}: {b['baseline']} → {b['moi']} (dung sai "
            f"{b['dung_sai']})"
        )
    print("đạt" if not bad else f"không đạt: {len(bad)} chỉ số")
    return 1 if bad else 0


if __name__ == "__main__":
    raise SystemExit(main())
