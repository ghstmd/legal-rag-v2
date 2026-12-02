"""Thử nghiệm C5a: xếp lại bằng cross-encoder `bge-reranker-v2-m3` (ONNX int8, CPU).

    uv run --with onnxruntime --with tokenizers python -m eval.thu_nghiem.cross_encoder tai
    uv run --with onnxruntime --with tokenizers python -m eval.thu_nghiem.cross_encoder do

`tai` tải model ONNX int8 từ Hugging Face (ghim revision) vào data/models/. `do` so các cách xếp
hạng trên bộ eval (240 câu có điều vàng), bộ dev 300 câu và 161 câu đã duyệt:

- fts: thứ tự FTS5.
- bge: FTS top 100 xếp lại theo bge-m3 (cách đang dùng).
- ce_bge_k: như bge, rồi cross-encoder xếp lại k kết quả đầu (k = 20, 30, 50).
- ce_fts_30: cross-encoder xếp lại 30 kết quả đầu của FTS (không dùng bge-m3).

Xếp lại đúng top 20 thì không đổi được Recall@20 (cùng một tập 20 điều), chỉ đổi R@5 và MRR.
Điểm cross-encoder được lưu đệm ở eval/cache/ce_scores.json để chạy lại không phải tính lại.
Chỉ là thử nghiệm: onnxruntime và tokenizers không nằm trong dependency của dự án.
"""

from __future__ import annotations

import argparse
import json
import os
import statistics
import time
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[2]
REPO = "onnx-community/bge-reranker-v2-m3-ONNX"
REVISION = "6f5ff65298512715a1e669753bc754d2bc8f367b"
FILES = ("onnx/model_int8.onnx", "tokenizer.json", "config.json")
MODEL_DIR = ROOT / "data" / "models" / "bge-reranker-v2-m3-int8"
CACHE = ROOT / "eval" / "cache" / "ce_scores.json"
DEV = ROOT / "eval" / "dev" / "hdpl_dev_v1.jsonl"


class CrossEncoder:
    """Điểm liên quan (logit) của cặp (câu hỏi, văn bản), chạy ONNX trên CPU."""

    def __init__(self, folder: Path = MODEL_DIR, max_len: int = 512, threads: int | None = None):
        import onnxruntime as ort
        from tokenizers import Tokenizer

        self.tok = Tokenizer.from_file(str(folder / "tokenizer.json"))
        self.tok.enable_truncation(max_length=max_len, strategy="only_second")
        self.tok.enable_padding(pad_id=self.tok.token_to_id("<pad>") or 1)
        opts = ort.SessionOptions()
        if threads:
            opts.intra_op_num_threads = threads
        self.sess = ort.InferenceSession(
            str(folder / "onnx" / "model_int8.onnx"), opts, providers=["CPUExecutionProvider"]
        )
        self.inputs = {i.name for i in self.sess.get_inputs()}

    def score(self, query: str, docs: list[str], batch: int = 16) -> list[float]:
        import numpy as np

        out: list[float] = []
        for i in range(0, len(docs), batch):
            enc = self.tok.encode_batch([(query, d) for d in docs[i : i + batch]])
            feeds = {
                "input_ids": np.array([e.ids for e in enc], dtype=np.int64),
                "attention_mask": np.array([e.attention_mask for e in enc], dtype=np.int64),
            }
            if "token_type_ids" in self.inputs:
                feeds["token_type_ids"] = np.zeros_like(feeds["input_ids"])
            logits = self.sess.run(None, feeds)[0]
            out += [float(x) for x in logits.reshape(len(enc), -1)[:, 0]]
        return out


def download() -> None:
    from huggingface_hub import hf_hub_download

    for f in FILES:
        p = hf_hub_download(REPO, f, revision=REVISION, local_dir=MODEL_DIR)
        print(f"{f}: {Path(p).stat().st_size / 1e6:.1f} MB")


def _questions() -> dict[str, list[dict[str, Any]]]:
    from eval.run_eval import load_datasets

    ev = [q for q in load_datasets() if q.get("dieu_ids")]
    dev = [q for q in load_datasets([DEV]) if q.get("dieu_ids")]
    ok = [q for q in load_datasets(only_approved=True) if q.get("dieu_ids")]
    return {"eval": ev, "dev": dev, "duyet": ok}


def run(ks: tuple[int, ...] = (20, 30, 50), threads: int | None = None) -> dict[str, Any]:
    from agent.llm import get_embedder
    from agent.loop import load_config
    from engine.search import rerank_hits, search
    from engine.store import Store
    from engine.vectors import node_text
    from eval.metrics import mrr, recall_at_k

    cfg = load_config()
    store = Store(ROOT / cfg["paths"]["legal_db"])
    embed = get_embedder(cfg)
    ce = CrossEncoder(threads=threads)
    cache: dict[str, float] = json.loads(CACHE.read_text()) if CACHE.exists() else {}
    timing: dict[int, list[float]] = {k: [] for k in (20, 30)}
    report: dict[str, Any] = {}

    def text(i: str) -> str:
        n = store.node(i) or {}
        return node_text(n.get("title"), n.get("content"))

    def ce_order(qid: str, q: str, ids: list[str]) -> list[str]:
        todo = [i for i in ids if f"{qid}|{i}" not in cache]
        if todo:
            for i, s in zip(todo, ce.score(q, [text(i) for i in todo]), strict=True):
                cache[f"{qid}|{i}"] = s
        return sorted(ids, key=lambda i: -cache[f"{qid}|{i}"])

    for name, qs in _questions().items():
        rankings: dict[str, list[tuple[list[str], list[str]]]] = {}
        for n, q in enumerate(qs, 1):
            hits = search(store, q["cau_hoi"], limit=100)
            fts = [h.id for h in hits]
            bge = [h.id for h in rerank_hits(store, q["cau_hoi"], hits, embed)[0]]
            gold = q["dieu_ids"]
            rankings.setdefault("fts", []).append((fts, gold))
            rankings.setdefault("bge", []).append((bge, gold))
            for k in ks:
                head = ce_order(q["id"], q["cau_hoi"], bge[:k])
                rankings.setdefault(f"ce_bge_{k}", []).append((head + bge[k:], gold))
            head = ce_order(q["id"], q["cau_hoi"], fts[:30])
            rankings.setdefault("ce_fts_30", []).append((head + fts[30:], gold))
            if n % 50 == 0:
                CACHE.write_text(json.dumps(cache))
                print(f"{name}: {n}/{len(qs)}", flush=True)
        report[name] = {
            way: {
                "so_cau": len(rs),
                "recall@5": round(statistics.mean(recall_at_k(r, g, 5) for r, g in rs), 4),
                "recall@20": round(statistics.mean(recall_at_k(r, g, 20) for r, g in rs), 4),
                "mrr": round(statistics.mean(mrr(r, g) for r, g in rs), 4),
            }
            for way, rs in rankings.items()
        }
    CACHE.write_text(json.dumps(cache))

    # Độ trễ: chấm lại (không dùng đệm) 30 câu đầu của bộ eval với k = 20 và 30.
    for q in _questions()["eval"][:30]:
        ids = [h.id for h in search(store, q["cau_hoi"], limit=30)]
        for k in timing:
            docs = [text(i) for i in ids[:k]]
            t0 = time.perf_counter()
            ce.score(q["cau_hoi"], docs)
            timing[k].append((time.perf_counter() - t0) * 1000)
    report["do_tre_ms"] = {
        f"top_{k}": {
            "p50": round(statistics.median(v)),
            "p95": round(sorted(v)[int(0.95 * (len(v) - 1))]),
        }
        for k, v in timing.items()
    }
    report["luong_cpu"] = threads or os.cpu_count()
    return report


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("tai", help="tải model ONNX int8 vào data/models/")
    d = sub.add_parser("do", help="đo R@5, R@20, MRR và độ trễ")
    d.add_argument("--k", type=int, nargs="+", default=[20, 30, 50])
    d.add_argument("--threads", type=int, help="số luồng CPU (mặc định: tất cả)")
    d.add_argument("--out", type=Path, default=ROOT / "eval" / "reports" / "thu-cross-encoder.json")
    args = ap.parse_args()
    if args.cmd == "tai":
        download()
        return 0
    report = run(tuple(args.k), args.threads)
    args.out.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
