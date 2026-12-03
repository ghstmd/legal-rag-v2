"""Thử nghiệm C5b: FTS5 trên văn bản đã tách từ bằng pyvi ("lao_động" là một token).

    uv run --with pyvi python -m eval.thu_nghiem.tach_tu dung   # dựng data/thu_nghiem/fts_tu.db
    uv run --with pyvi python -m eval.thu_nghiem.tach_tu do     # so với FTS hiện tại

Cách hiện tại chỉ mục theo âm tiết và ghép cụm hai âm tiết liền nhau thành phrase khi truy vấn
(`engine/search.py` `build_query`). Ở đây cả văn bản lẫn câu hỏi được tách từ, từ ghép nối bằng
"_" và là một token (`tokenchars '_'`). Câu hỏi bỏ cụm hỏi đáp, mở rộng đồng nghĩa và bỏ hư từ
giống `build_query`. Trọng số bm25 giữ nguyên (tên 5, nội dung 1, đường dẫn 2).

So trên bộ eval (240 câu có điều vàng), bộ dev 300 câu và 161 câu đã duyệt, cả FTS đơn thuần lẫn
FTS top 100 rồi xếp lại theo bge-m3 (cách đang chạy). Không đổi legal.db; chỉ là thử nghiệm.
"""

from __future__ import annotations

import argparse
import json
import sqlite3
import statistics
import time
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[2]
DB = ROOT / "data" / "thu_nghiem" / "fts_tu.db"


def seg(text: str) -> str:
    from pyvi import ViTokenizer

    return ViTokenizer.tokenize(text or "").lower()


def build(legal_db: Path) -> int:
    DB.parent.mkdir(parents=True, exist_ok=True)
    DB.unlink(missing_ok=True)
    src = sqlite3.connect(f"file:{legal_db}?mode=ro&immutable=1", uri=True)
    con = sqlite3.connect(DB)
    con.execute(
        "CREATE VIRTUAL TABLE fts_tu USING fts5(node_id UNINDEXED, title, content, path, "
        "tokenize = \"unicode61 remove_diacritics 0 tokenchars '_'\")"
    )
    n = 0
    t0 = time.monotonic()
    rows = src.execute("SELECT id, title, content, path FROM nodes WHERE kind = 'dieu'")
    batch: list[tuple[str, str, str, str]] = []
    for nid, title, content, path in rows:
        batch.append((nid, seg(title), seg(content), seg(path)))
        n += 1
        if len(batch) == 2000:
            con.executemany("INSERT INTO fts_tu VALUES (?, ?, ?, ?)", batch)
            batch = []
            print(f"{n} điều, {time.monotonic() - t0:.0f} s", flush=True)
    con.executemany("INSERT INTO fts_tu VALUES (?, ?, ?, ?)", batch)
    con.commit()
    con.execute("INSERT INTO fts_tu(fts_tu) VALUES ('optimize')")
    con.commit()
    return n


def query_terms(question: str) -> list[str]:
    """Như build_query nhưng tách từ thay cho ghép cụm hai âm tiết."""
    from engine.search import FUNCTION_WORDS, MAX_TERMS, QUESTION_PHRASES, _tokens, load_synonyms

    text = " " + " ".join(_tokens(question)) + " "
    extra: list[str] = []
    for k, terms in load_synonyms():
        if " " + " ".join(_tokens(k)) + " " in text:
            for t in terms:
                extra += seg(t).split()
    for p in QUESTION_PHRASES:
        text = text.replace(" " + " ".join(_tokens(p)) + " ", " | ")
    fw = set(FUNCTION_WORDS)
    words: list[str] = []
    for chunk in text.split("|"):
        for w in seg(chunk).split():
            if "_" in w or (w not in fw and (len(w) > 1 or w.isdigit())):
                words.append(w)
    return list(dict.fromkeys([*extra, *words]))[:MAX_TERMS]


def search_tu(con: sqlite3.Connection, question: str, limit: int) -> list[str]:
    terms = query_terms(question)
    if not terms:
        return []
    q = " OR ".join('"' + t.replace('"', '""') + '"' for t in terms)
    rows = con.execute(
        "SELECT node_id, bm25(fts_tu, 0.0, 5.0, 1.0, 2.0) AS s FROM fts_tu WHERE fts_tu MATCH ? "
        "ORDER BY s LIMIT ?",
        (q, limit),
    ).fetchall()
    return [r[0] for r in rows]


def run() -> dict[str, Any]:
    from agent.llm import get_embedder
    from agent.loop import load_config
    from engine.search import Hit, rerank_hits, search
    from engine.store import Store
    from eval.metrics import mrr, recall_at_k
    from eval.run_eval import load_datasets

    cfg = load_config()
    store = Store(ROOT / cfg["paths"]["legal_db"])
    embed = get_embedder(cfg)
    con = sqlite3.connect(f"file:{DB}?mode=ro", uri=True)
    sets = {
        "eval": [q for q in load_datasets() if q.get("dieu_ids")],
        "dev": [
            q
            for q in load_datasets([ROOT / "eval" / "dev" / "hdpl_dev_v1.jsonl"])
            if q.get("dieu_ids")
        ],
        "duyet": [q for q in load_datasets(only_approved=True) if q.get("dieu_ids")],
    }
    report: dict[str, Any] = {}
    ms: list[float] = []
    for name, qs in sets.items():
        ways: dict[str, list[tuple[list[str], list[str]]]] = {}
        for q in qs:
            gold = q["dieu_ids"]
            hits = search(store, q["cau_hoi"], limit=100)
            t0 = time.perf_counter()
            tu = search_tu(con, q["cau_hoi"], 100)
            ms.append((time.perf_counter() - t0) * 1000)
            ways.setdefault("fts", []).append(([h.id for h in hits], gold))
            ways.setdefault("tu", []).append((tu, gold))
            ways.setdefault("fts_bge", []).append(
                ([h.id for h in rerank_hits(store, q["cau_hoi"], hits, embed)[0]], gold)
            )
            tu_hits = [Hit(i, "", "", "", 0.0) for i in tu]
            ways.setdefault("tu_bge", []).append(
                ([h.id for h in rerank_hits(store, q["cau_hoi"], tu_hits, embed)[0]], gold)
            )
        report[name] = {
            way: {
                "so_cau": len(rs),
                **{
                    f"recall@{k}": round(statistics.mean(recall_at_k(r, g, k) for r, g in rs), 4)
                    for k in (5, 20, 100)
                },
                "mrr": round(statistics.mean(mrr(r, g) for r, g in rs), 4),
            }
            for way, rs in ways.items()
        }
    report["tim_tu_ms"] = {
        "p50": round(statistics.median(ms), 1),
        "p95": round(sorted(ms)[int(0.95 * (len(ms) - 1))], 1),
    }
    return report


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("dung", help="dựng data/thu_nghiem/fts_tu.db từ legal.db")
    d = sub.add_parser("do", help="so R@5, R@20, R@100, MRR với FTS hiện tại")
    d.add_argument("--out", type=Path, default=ROOT / "eval" / "reports" / "thu-tach-tu.json")
    args = ap.parse_args()
    if args.cmd == "dung":
        from agent.loop import load_config

        n = build(ROOT / load_config()["paths"]["legal_db"])
        print(f"đã dựng {DB} với {n} điều")
        return 0
    report = run()
    args.out.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
