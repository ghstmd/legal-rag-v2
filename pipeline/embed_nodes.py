"""Embedding mọi điều pháp điển rồi ghi vào bảng vec_dieu của legal.db (make embed).

    python -m pipeline.embed_nodes            # chạy sau make build; cần Ollama có model [embed]

Vector chỉ dùng để xếp lại top kết quả FTS theo nghĩa (engine/vectors.py). Đo trên 240 câu eval có
điều vàng (bge-m3): Recall@20 của FTS 0,555, xếp lại top 100 FTS theo nghĩa 0,621; bộ dev 300 câu
từ hdpl (eval/dev/) cũng tăng 0,515 → 0,566.

Bộ đệm data/embeddings.db giữ vector theo (model, mã băm văn bản): dừng giữa chừng thì chạy lại để
làm tiếp, dựng lại legal.db thì chỉ embedding điều đổi nội dung. make build cũng tự nạp vector từ
bộ đệm nếu có. Không chạy lúc make serve đang mở legal.db.
"""

from __future__ import annotations

import argparse
import sqlite3
import sys
import time
from pathlib import Path

from engine import vectors

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_CACHE = ROOT / "data" / "embeddings.db"


def embed_db(db: Path, cache: Path, model: str, embed, batch: int = 64, log=print) -> dict:
    con = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
    texts = vectors.dieu_texts(con)
    con.close()
    t0 = time.monotonic()
    filled = vectors.fill_cache(cache, model, texts, embed, batch=batch, log=log)
    log(f"bộ đệm: {filled['da_co']} có sẵn, {filled['moi']} mới ({time.monotonic() - t0:.0f} s)")
    out = vectors.write_vectors(db, cache, model)
    log(f"vec_dieu: {out['co_vector']}/{out['so_dieu']} điều có vector ({model})")
    return {**filled, **out}


def main(argv: list[str] | None = None) -> int:
    from agent.llm import get_embedder
    from agent.loop import load_config

    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawTextHelpFormatter)
    ap.add_argument("--config", type=Path)
    ap.add_argument("--db", type=Path, help="mặc định paths.legal_db trong config")
    ap.add_argument("--cache", type=Path, default=DEFAULT_CACHE)
    args = ap.parse_args(argv)
    cfg = load_config(args.config)
    db = args.db or ROOT / cfg.get("paths", {}).get("legal_db", "data/legal.db")
    embed = get_embedder(cfg)
    if embed is None:
        print("[embed].model trống trong config: không dựng vector", file=sys.stderr)
        return 2
    embed_db(db, args.cache, embed.model, embed, batch=int(cfg["embed"].get("batch", 64)))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
