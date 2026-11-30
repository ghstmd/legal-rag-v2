"""Sinh trang báo cáo eval tĩnh (Markdown) từ eval/reports/*.json, để đưa vào README và trang
eval của giao diện.

    python -m eval.report_page            # ghi eval/reports/BAO_CAO.md
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
REPORTS = ROOT / "eval" / "reports"
COLS = (
    "so_cau",
    "recall@5",
    "recall@20",
    "mrr",
    "trich_dan_precision",
    "trich_dan_recall",
    "hanh_vi_dung",
    "y_chinh_dung",
    "p50_ms",
    "p95_ms",
    "p95_ms_gom_cho",
    "so_cau_cho_gioi_han",
    "so_buoc_tb",
    "llm_calls_tb",
)


def latest_reports(reports: Path = REPORTS) -> dict[str, dict[str, Any]]:
    """Báo cáo mới nhất theo chế độ (fts, agent, agent-quick…)."""
    out: dict[str, dict[str, Any]] = {}
    for f in sorted(reports.glob("*.json")):
        if f.name.startswith(("build-", "baseline-")):  # baseline-* là bản sao để so hồi quy
            continue
        try:
            r = json.loads(f.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            continue
        if "che_do" not in r:
            continue
        r["_file"] = f.name
        cur = out.get(r["che_do"])
        if cur is None or r["ngay"] >= cur["ngay"]:
            out[r["che_do"]] = r
    return out


def _fmt(v: Any) -> str:
    if v is None:
        return "–"
    if isinstance(v, float):
        return f"{v:.3f}" if v < 10 else f"{v:.0f}"
    return str(v)


def table(report: dict[str, Any]) -> list[str]:
    cols = [c for c in COLS if c in report["chi_so"]["tong"]]
    lines = ["| Nhóm | " + " | ".join(cols) + " |", "|---|" + "---|" * len(cols)]
    rows = [("**tổng**", report["chi_so"]["tong"]), *report["chi_so"].get("theo_nhom", {}).items()]
    for name, block in rows:
        lines.append(f"| {name} | " + " | ".join(_fmt(block.get(c)) for c in cols) + " |")
    return lines


def _retrieval(r: dict[str, Any]) -> str:
    """Cấu hình truy xuất của lượt chạy: đọc kèm, xếp lại theo nghĩa (báo cáo cũ không có)."""
    parts = []
    if r.get("doc_kem"):
        parts.append(f"đọc kèm {r['doc_kem']}")
    if x := r.get("xep_lai"):
        s = f"xếp lại top {x.get('top')} theo nghĩa (`{x.get('model')}`"
        s += f", {x['so_loi']} lần embedding lỗi)" if x.get("so_loi") else ")"
        parts.append(s)
    return ", ".join(parts)


def render(reports: dict[str, dict[str, Any]]) -> str:
    lines = ["# Báo cáo eval", "", "Sinh tự động bởi `python -m eval.report_page`.", ""]
    if not reports:
        return "\n".join([*lines, "Chưa có báo cáo eval nào."]) + "\n"
    for mode, r in sorted(reports.items()):
        lines += [f"## {mode}", ""]
        meta = [f"commit `{r.get('commit')}`", f"ngày {r['ngay'][:10]}", f"{r['so_cau']} câu"]
        if r.get("model"):
            meta.append(f"model `{r.get('provider')}/{r['model']}`, prompt `{r.get('prompt')}`")
        meta.append(f"đã duyệt {r.get('so_cau_da_duyet', 0)}/{r['so_cau']}")
        if truy_xuat := _retrieval(r):
            meta.append(truy_xuat)
        lines += ["; ".join(meta) + f" (`{r['_file']}`).", ""]
        if r.get("chua_chay"):
            thieu = ", ".join(f"{g} {n}" for g, n in r["chua_chay"]["theo_nhom"].items())
            lines += [f"Chốt sớm: chưa chạy {r['chua_chay']['so_cau']} câu ({thieu}).", ""]
        if r.get("canh_bao_loi_thoi_dung") is not None:
            lines += [f"Tỷ lệ câu lỗi thời có cảnh báo: {r['canh_bao_loi_thoi_dung']:.3f}.", ""]
        lines += [*table(r), ""]
    return "\n".join(lines)


def main() -> int:
    out = REPORTS / "BAO_CAO.md"
    out.write_text(render(latest_reports()), encoding="utf-8")
    print(f"ghi {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
