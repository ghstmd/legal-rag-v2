"""Chạy các câu demo qua /api/chat (luồng SSE mà giao diện dùng), đo thời gian, ghi báo cáo.

    make serve                     # ở terminal khác
    python -m eval.demo            # 10 câu trong eval/demo/cau_demo.json, nghỉ 20 s giữa các câu

Nghỉ giữa các câu để không chạm giới hạn lượt gọi mỗi phút của gói miễn phí, giống nhịp hỏi
khi demo. Thời gian mỗi câu không gồm thời gian chờ giới hạn đó (nếu có, ghi riêng).
Báo cáo: eval/reports/demo-<ngày>.json.
"""

from __future__ import annotations

import argparse
import json
import time
from collections.abc import Callable
from datetime import date
from pathlib import Path
from typing import Any

import httpx

from eval.metrics import percentile

ROOT = Path(__file__).resolve().parent.parent
DEMOS = ROOT / "eval" / "demo" / "cau_demo.json"
REPORTS = ROOT / "eval" / "reports"


def ask(
    client: httpx.Client,
    question: str,
    history: list[dict[str, Any]] | None = None,
    session: str = "demo",
) -> dict[str, Any]:
    """Một câu hỏi qua /api/chat. Trả kết quả cuối (sự kiện ket_thuc) kèm thời gian đo được."""
    t0 = time.monotonic()
    first_token: float | None = None
    end: dict[str, Any] = {}
    body = {"cau_hoi": question, "session_id": session, "lich_su": history or []}
    with client.stream("POST", "/api/chat", json=body) as r:
        r.raise_for_status()
        event = None
        for line in r.iter_lines():
            if line.startswith("event: "):
                event = line[7:]
            elif line.startswith("data: "):
                if event == "token" and first_token is None:
                    first_token = time.monotonic() - t0
                elif event == "ket_thuc":
                    end = json.loads(line[6:])
    total = time.monotonic() - t0
    wait = (end.get("thong_ke") or {}).get("cho_gioi_han_ms", 0) / 1000
    return {
        **end,
        "s": round(total - wait, 2),
        "s_gom_cho": round(total, 2),
        "token_dau_s": None if first_token is None else round(first_token - wait, 2),
    }


def run(
    demos: list[dict[str, Any]],
    client: httpx.Client,
    pause: float = 20.0,
    sleep: Callable[[float], None] = time.sleep,
    log: Callable[..., None] = print,
) -> list[dict[str, Any]]:
    rows = []
    for k, d in enumerate(demos):
        if k:
            sleep(pause)
        history = []
        for q in d.get("truoc", []):  # lượt trước của câu nối tiếp, cùng phiên
            prev = ask(client, q, session=d["id"])
            history.append({"hoi": q, "dap": prev.get("markdown") or ""})
        r = ask(client, d["cau_hoi"], history, session=d["id"])
        ok = r.get("loai") == d["hanh_vi"] and (
            d["hanh_vi"] != "tra_loi" or bool(r.get("trich_dan"))
        )
        row = {
            "id": d["id"],
            "nhom": d["nhom"],
            "mong_doi": d["hanh_vi"],
            "loai": r.get("loai"),
            "dat": ok,
            "so_trich_dan": len(r.get("trich_dan") or []),
            "s": r["s"],
            "s_gom_cho": r["s_gom_cho"],
            "token_dau_s": r["token_dau_s"],
            "markdown": r.get("markdown"),
        }
        rows.append(row)
        log(f"{d['id']} {row['loai']} {'đạt' if ok else 'KHÔNG ĐẠT'} {row['s']} s")
    return rows


def summary(rows: list[dict[str, Any]]) -> dict[str, Any]:
    times = [r["s"] for r in rows]
    return {
        "so_cau": len(rows),
        "dat": sum(r["dat"] for r in rows),
        "p50_s": round(percentile(times, 50) or 0, 1),
        "p95_s": round(percentile(times, 95) or 0, 1),
        "so_cau_cho_gioi_han": sum(r["s_gom_cho"] - r["s"] > 0.5 for r in rows),
    }


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawTextHelpFormatter)
    ap.add_argument("--url", default="http://127.0.0.1:8000")
    ap.add_argument("--demo", type=Path, default=DEMOS)
    ap.add_argument("--nghi", type=float, default=20.0, help="giây nghỉ giữa các câu")
    args = ap.parse_args(argv)
    demos = json.loads(args.demo.read_text(encoding="utf-8"))
    with httpx.Client(base_url=args.url, timeout=300) as client:
        rows = run(demos, client, args.nghi)
        health = client.get("/health").json()  # sau khi chạy: trạng thái xếp lại đã biết
    out = {
        "ngay": date.today().isoformat(),
        "llm": (health.get("llm") or {}).get("model"),
        "xep_lai_theo_nghia": (health.get("xep_lai_theo_nghia") or {}).get("trang_thai"),
        **summary(rows),
        "cau": rows,
    }
    path = REPORTS / f"demo-{out['ngay']}.json"
    path.write_text(json.dumps(out, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({k: v for k, v in out.items() if k != "cau"}, ensure_ascii=False))
    print(f"báo cáo: {path}")
    return 0 if out["dat"] == out["so_cau"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
