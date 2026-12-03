"""Chạy eval và ghi báo cáo eval/reports/<ngày>-<commit>-<chế độ>.json.

    python -m eval.run_eval --che-do fts              # chỉ truy xuất FTS, không tốn lượt LLM
    python -m eval.run_eval --che-do agent --quick    # 60 câu (make eval-quick)
    python -m eval.run_eval --che-do agent --lo 40    # chạy tiếp tối đa 40 câu rồi dừng (make eval)
    python -m eval.run_eval --che-do agent --cham     # thêm model chấm ý chính (Ollama)

Agent chạy theo lô và ghi tiếp được: mỗi câu xong ghi một dòng vào eval/cache/run-<tên>.jsonl;
chạy lại thì bỏ qua câu đã có. Hết lượt gói miễn phí giữa chừng thì dừng, giữ phần đã chạy
(mã thoát 3). Lời gọi LLM được cache theo nội dung trong logs.db nên chạy lại không tốn lượt.
Báo cáo chỉ ghi khi đã chạy hết các câu đã chọn.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import subprocess
import sys
import time
from collections import Counter, defaultdict
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any

from eval.metrics import summarize

ROOT = Path(__file__).resolve().parent.parent
DATASETS = ROOT / "eval" / "datasets"
CACHE = ROOT / "eval" / "cache"
REPORTS = ROOT / "eval" / "reports"
QUICK_N = 60


def load_datasets(
    paths: list[Path] | None = None, only_approved: bool = False
) -> list[dict[str, Any]]:
    files = paths or sorted(DATASETS.glob("*.jsonl"))
    rows: list[dict[str, Any]] = []
    seen: set[str] = set()
    for f in files:
        for line in f.read_text(encoding="utf-8").splitlines():
            if not line.strip():
                continue
            r = json.loads(line)
            if r["id"] in seen:
                raise ValueError(f"id trùng giữa các bộ eval: {r['id']} ({f.name})")
            seen.add(r["id"])
            r["_bo"] = f.stem
            if only_approved and r.get("duyet") is not True:
                continue
            rows.append(r)
    return rows


def quick_subset(rows: list[dict[str, Any]], n: int = QUICK_N) -> list[dict[str, Any]]:
    """n câu chia theo tỷ lệ nhóm, chọn cố định theo băm id (không đổi giữa các lần chạy)."""
    groups: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for r in rows:
        groups[r["nhom"]].append(r)
    for g in groups.values():
        g.sort(key=lambda r: hashlib.sha1(r["id"].encode()).hexdigest())
    total = len(rows)
    quotas = {g: max(1, round(n * len(v) / total)) for g, v in groups.items()}
    while sum(quotas.values()) > n:
        quotas[max(quotas, key=quotas.get)] -= 1
    out = [r for g, v in sorted(groups.items()) for r in v[: quotas[g]]]
    return sorted(out, key=lambda r: r["id"])


def git_commit() -> str:
    try:
        return subprocess.run(
            ["git", "rev-parse", "--short", "HEAD"],
            cwd=ROOT,
            capture_output=True,
            text=True,
            check=True,
        ).stdout.strip()
    except (OSError, subprocess.CalledProcessError):
        return "unknown"


def _cited(res: dict[str, Any]) -> list[str]:
    rows = (res.get("bang") or {}).get("hang", [])
    return list(
        dict.fromkeys(
            [
                *(c for y in res.get("y", []) for c in y.get("trich_dan", [])),
                *(c for r in rows for c in r.get("trich_dan", [])),
            ]
        )
    )


def row_metrics(q: dict[str, Any], res: dict[str, Any]) -> dict[str, Any]:
    """Một dòng cho eval/metrics.summarize từ câu eval và kết quả."""
    row: dict[str, Any] = {
        "id": q["id"],
        "nhom": q["nhom"],
        "gold": q.get("dieu_ids") or [],
        "retrieved": res.get("da_xem", []),
        "hanh_vi_vang": q.get("hanh_vi"),
    }
    if "loai" in res:  # chế độ agent
        st = res.get("thong_ke", {})
        wait = st.get("cho_gioi_han_ms")
        row.update(
            cited=_cited(res),
            hanh_vi=res["loai"],
            # Độ trễ xử lý: bỏ thời gian chờ giới hạn lượt theo phút (gói miễn phí), vì nó phụ
            # thuộc nhịp chạy eval chứ không phải hệ thống. Lượt chạy cũ không có trường này.
            ms=st["ms"] - wait if st.get("ms") is not None and wait is not None else st.get("ms"),
            ms_tong=st.get("ms"),
            cho_ms=wait,
            steps=st.get("buoc"),
            llm_calls=st.get("llm_calls"),
            error=res.get("loi"),
            judge=res.get("_cham"),
            # Lượt chạy cũ không lưu trường "bang": nhận ra bảng qua dòng tiêu đề trong markdown.
            co_bang=bool(res.get("bang")) or "| Căn cứ |" in (res.get("markdown") or ""),
            can_bang=bool(q.get("can_bang")),
        )
    return row


# --------------------------------------------------------------------------- chế độ


def run_fts(
    questions: list[dict[str, Any]], store, limit: int = 20, embed=None, depth: int = 100
) -> list[dict[str, Any]]:
    """FTS trên câu hỏi gốc; có `embed` thì lấy `depth` kết quả rồi xếp lại theo nghĩa."""
    from engine.search import rerank_hits, search

    out = []
    for q in questions:
        if not q.get("dieu_ids"):
            continue
        t0 = time.monotonic()
        hits = search(store, q["cau_hoi"], limit=max(limit, depth) if embed else limit)
        if embed is not None:
            hits, _ = rerank_hits(store, q["cau_hoi"], hits, embed, getattr(embed, "model", None))
        res = {"da_xem": [h.id for h in hits[:limit]]}
        row = row_metrics(q, res)
        row["ms"] = int((time.monotonic() - t0) * 1000)
        out.append(row)
    return out


def _compact(res: dict[str, Any]) -> dict[str, Any]:
    keep = (
        "loai",
        "y",
        "bang",
        "canh_bao",
        "ghi_chu",
        "cau_hoi_lai",
        "lua_chon",
        "da_xem",
        "da_doc",
        "thong_ke",
        "model",
        "cac_model",
        "chuyen_model",
        "prompt",
        "loi",
        "markdown",
    )
    out = {k: res.get(k) for k in keep}
    out["buoc"] = [{"tool": s["tool"], "args": s["args"]} for s in res.get("buoc", [])]
    return out


OVERLOAD_WAITS = (30.0, 60.0, 120.0)  # giây chờ trước mỗi lần thử lại câu gặp quá tải (5xx)


def run_agent(
    questions: list[dict[str, Any]],
    agent,
    run_file: Path,
    max_new: int | None,
    log=print,
    sleep=time.sleep,
) -> tuple[dict[str, dict[str, Any]], bool]:
    """Chạy agent cho các câu chưa có trong run_file. Trả về (kết quả theo id, đã xong hết).

    Quá tải (5xx) thì chờ rồi chạy lại cả câu, tối đa len(OVERLOAD_WAITS) lần.
    """
    done: dict[str, dict[str, Any]] = {}
    if run_file.exists():
        for line in run_file.read_text(encoding="utf-8").splitlines():
            if line.strip():
                r = json.loads(line)
                done[r["id"]] = r["ket_qua"]
    todo = [q for q in questions if q["id"] not in done]
    log(f"agent: {len(done)} câu đã có, {len(todo)} câu còn lại")
    run_file.parent.mkdir(parents=True, exist_ok=True)
    new = 0
    with run_file.open("a", encoding="utf-8") as f:
        for q in todo:
            if max_new is not None and new >= max_new:
                break
            res = agent.answer(q["cau_hoi"])
            for wait in OVERLOAD_WAITS:
                if not str(res.get("loi") or "").startswith("qua_tai"):
                    break
                log(f"  {q['id']}: quá tải, chờ {wait:.0f} s rồi chạy lại câu này")
                sleep(wait)
                res = agent.answer(q["cau_hoi"])
            # Hết lượt, vẫn quá tải hoặc lỗi LLM (khóa bị từ chối, lỗi HTTP): dừng, không ghi
            # câu này, để lần chạy sau làm lại thay vì tính như một câu trả lời sai.
            loi = str(res.get("loi") or "")
            if loi.startswith(("het_luot", "qua_tai", "loi_llm")):
                log(f"  dừng ở {q['id']}: {loi[:300]}")
                return done, False
            done[q["id"]] = _compact(res)
            f.write(
                json.dumps({"id": q["id"], "ket_qua": done[q["id"]]}, ensure_ascii=False) + "\n"
            )
            f.flush()
            new += 1
            log(
                f"  {q['id']} [{q['nhom']}] {res['loai']} · {len(_cited(res))} trích dẫn · "
                f"{res['thong_ke']['llm_calls']} lượt · {res['thong_ke']['ms']} ms"
                + (f" · lỗi {res['loi']}" if res.get("loi") else "")
            )
    return done, all(q["id"] in done for q in questions)


def stale_warning_rate(
    questions: list[dict[str, Any]], results: dict[str, dict[str, Any]]
) -> float | None:
    """Tỷ lệ câu nhóm lỗi thời mà câu trả lời có cảnh báo lỗi thời."""
    need = [q for q in questions if q.get("can_canh_bao_loi_thoi") and q["id"] in results]
    if not need:
        return None
    ok = sum(
        1
        for q in need
        if any("thay đổi" in w or "lỗi thời" in w for w in results[q["id"]].get("canh_bao") or [])
    )
    return round(ok / len(need), 4)


def write_report(
    mode: str,
    rows: list[dict[str, Any]],
    questions: list[dict[str, Any]],
    extra: dict[str, Any],
    out_dir: Path = REPORTS,
    name: str | None = None,
    tag: str | None = None,
) -> Path:
    """Ghi báo cáo <ngày>-<commit>-[<tag>-]<chế độ>.json. tag (tên lượt `--ten`) để hai lượt cùng
    ngày, cùng commit không ghi đè lên nhau."""
    commit = git_commit()
    metrics = summarize(rows)
    report = {
        "che_do": mode,
        "ngay": datetime.now(UTC).isoformat(timespec="seconds"),
        "commit": commit,
        **extra,
        "bo_eval": dict(sorted(Counter(q["_bo"] for q in questions).items())),
        "so_cau": len(questions),
        "so_cau_da_duyet": sum(1 for q in questions if q.get("duyet") is True),
        "chi_so": metrics,
    }
    out_dir.mkdir(parents=True, exist_ok=True)
    prefix = f"{date.today().isoformat()}-{commit}-" + (f"{tag}-" if tag else "")
    path = out_dir / f"{name or prefix + mode}.json"
    path.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return path


# --------------------------------------------------------------------------- CLI


def report_mode(base: str, args: argparse.Namespace) -> str:
    """Chế độ ghi trong báo cáo. Tập câu khác (rút gọn, chỉ câu đã duyệt) thì chế độ khác, để
    BAO_CAO.md (lấy báo cáo mới nhất mỗi chế độ) không thay số của bộ đầy đủ bằng số tập con."""
    return base + ("-quick" if args.quick else "") + ("-da-duyet" if args.chi_da_duyet else "")


def xep_lai_info(agent) -> dict[str, Any] | None:
    """Cấu hình xếp lại theo nghĩa của agent; None nếu tắt (không có vector hoặc xep_lai_top 0).
    `so_loi`: số lần embedding câu tìm không ra vector trong lần gọi run_eval này (khi đó
    tim_kiem giữ thứ tự FTS)."""
    embed = getattr(agent, "embed", None)
    if embed is None or agent.cfg.xep_lai_top <= 0:
        return None
    return {
        "model": getattr(embed, "model", None),
        "top": agent.cfg.xep_lai_top,
        "so_loi": getattr(embed, "so_loi", 0),
    }


def run_name(agent) -> str:
    """Tên mặc định của file lượt chạy: prompt-provider-model, thêm hậu tố khi bật đọc kèm, xếp
    lại theo nghĩa hoặc tắt tool, để đổi cấu hình không vô tình ghi tiếp vào lượt chạy cũ."""
    name = f"{agent.cfg.prompt}-{agent.llm.provider}-{agent.llm.model}"
    if agent.cfg.doc_kem:
        name += f"-dockem{agent.cfg.doc_kem}"
    if xep_lai_info(agent):
        name += f"-xeplai{agent.cfg.xep_lai_top}"
    if agent.cfg.tat_tool:  # ví dụ chế độ công khai tắt mo_van_ban_goc
        name += "-tat-" + "-".join(sorted(agent.cfg.tat_tool))
    return name.replace("/", "_").replace(":", "_")


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawTextHelpFormatter)
    ap.add_argument("--che-do", choices=["fts", "agent"], default="fts")
    ap.add_argument("--quick", action="store_true", help=f"chỉ {QUICK_N} câu")
    ap.add_argument(
        "--dataset", type=Path, action="append", help="mặc định mọi eval/datasets/*.jsonl"
    )
    ap.add_argument("--chi-da-duyet", action="store_true", help="chỉ các câu duyet = true")
    ap.add_argument("--lo", type=int, help="số câu mới tối đa trong lần chạy này")
    ap.add_argument("--ten", help="tên lượt chạy (file ghi tiếp trong eval/cache/)")
    ap.add_argument("--provider", choices=["gemini", "claude", "ollama"])
    ap.add_argument("--cham", action="store_true", help="chấm ý chính bằng model chấm")
    ap.add_argument(
        "--chot",
        action="store_true",
        help="không chạy câu mới; ghi báo cáo từ các câu đã có, kèm số câu còn thiếu",
    )
    ap.add_argument(
        "--xep-lai", action="store_true", help="fts: xếp lại top kết quả theo nghĩa ([embed])"
    )
    ap.add_argument(
        "--khong-cache",
        action="store_true",
        help="agent: không dùng cache lời gọi LLM (đo lại độ trễ và dao động giữa các lượt)",
    )
    ap.add_argument("--config", type=Path)
    ap.add_argument("--out-dir", type=Path, default=REPORTS)
    args = ap.parse_args(argv)

    from agent.loop import load_config
    from engine.store import LogStore, Store

    cfg = load_config(args.config)
    if args.provider:
        cfg.setdefault("llm", {})["provider"] = args.provider
    paths = cfg.get("paths", {})
    store = Store(ROOT / paths.get("legal_db", "data/legal.db"))
    questions = load_datasets(args.dataset, args.chi_da_duyet)
    if args.quick:
        questions = quick_subset(questions)
    meta = store.meta()
    extra: dict[str, Any] = {
        "legal_db": {k: meta.get(k) for k in ("build_commit", "schema_version")}
    }

    if args.che_do == "fts":
        embed = None
        if args.xep_lai:
            from agent.llm import get_embedder

            embed = get_embedder(cfg)
            if embed is None or store.meta().get("embed_model") != embed.model:
                print("legal.db chưa có vector của [embed].model (make embed)", file=sys.stderr)
                return 2
        depth = int(cfg.get("agent", {}).get("xep_lai_top", 100))
        rows = run_fts(questions, store, embed=embed, depth=depth)
        extra["ghi_chu"] = "Chỉ truy xuất FTS trên câu có dieu_ids; không gọi LLM."
        if embed is not None:
            extra["xep_lai"] = {"model": embed.model, "top": depth}
        mode = report_mode("fts" + ("-xep-lai" if embed else ""), args)
        path = write_report(mode, rows, questions, extra, args.out_dir, tag=args.ten)
        print(json.dumps(summarize(rows)["tong"], ensure_ascii=False))
        print(f"báo cáo: {path}")
        return 0

    from agent.loop import build_agent
    from engine.graph import Graph

    logs = LogStore(ROOT / paths.get("logs_db", "data/logs.db"))
    # Không chuyển sang model dự phòng giữa lượt: hết lượt thì dừng, hôm sau chạy tiếp,
    # để mọi câu trong một báo cáo do cùng một model trả lời.
    cfg.setdefault("llm", {})["fallback"] = []
    agent = build_agent(cfg, store, Graph.load(store), logs=logs, cache=not args.khong_cache)
    name = (args.ten or run_name(agent)) + ("-quick" if args.quick else "")
    run_file = CACHE / f"run-{name}.jsonl"
    results, finished = run_agent(questions, agent, run_file, 0 if args.chot else args.lo)
    if args.chot and not finished:
        missing = [q for q in questions if q["id"] not in results]
        extra["chua_chay"] = {
            "so_cau": len(missing),
            "theo_nhom": dict(sorted(Counter(q["nhom"] for q in missing).items())),
            "ghi_chu": "Chốt trước khi chạy đủ bộ eval; chỉ số chỉ tính trên các câu đã chạy.",
        }
        questions = [q for q in questions if q["id"] in results]
    elif not finished:
        print(
            f"chưa xong: {len(results)}/{len(questions)} câu; chạy lại lệnh này để làm tiếp "
            f"({run_file})"
        )
        return 3
    if args.cham:
        from eval.judge import judge_results

        judge_results(cfg, questions, results, logs)
    rows = [row_metrics(q, results[q["id"]]) for q in questions]
    extra.update(
        model=agent.llm.model,
        provider=agent.llm.provider,
        prompt=agent.cfg.prompt,
        doc_kem=agent.cfg.doc_kem,
        xep_lai=xep_lai_info(agent),
        tat_tool=list(agent.cfg.tat_tool),
        lan_chay=run_file.name,
        canh_bao_loi_thoi_dung=stale_warning_rate(questions, results),
    )
    path = write_report(
        report_mode("agent", args), rows, questions, extra, args.out_dir, tag=args.ten
    )
    print(json.dumps(summarize(rows)["tong"], ensure_ascii=False))
    print(f"báo cáo: {path}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
