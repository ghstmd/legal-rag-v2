"""Tóm tắt đề mục và chương của cây pháp điển bằng Ollama, ghi data/summaries.jsonl.

    python -m pipeline.summarize_nodes                 # mọi đề mục rồi mọi chương, ghi tiếp được
    python -m pipeline.summarize_nodes --limit 20      # thử trên 20 nút
    python -m pipeline.summarize_nodes --model qwen3:8b

Chỉ viết cho đề mục và chương, không viết cho từng điều. Mô hình chỉ thấy tên các mục con
(chương, điều), không thấy nội dung điều. Tóm tắt chỉ dùng để điều hướng khi duyệt cây, không
bao giờ dùng làm căn cứ trả lời. Mỗi dòng ghi kèm model, phiên bản prompt và ngày sinh.
File được commit để người khác dựng lại DB không cần GPU (build_db nạp vào nodes.summary).
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sqlite3
import sys
import threading
import time
import tomllib
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx

from ingest.download import DEFAULT_CONFIG, ROOT

PROMPT_NAME = "tom_tat_nut_v1"
PROMPT_PATH = ROOT / "agent" / "prompts" / f"{PROMPT_NAME}.md"
DEFAULT_OUT = ROOT / "data" / "summaries.jsonl"
MAX_INPUT_CHARS = 3500
MAX_CHILDREN = 50
LEAD_RE = re.compile(r"^(?:Phần|Đề mục|Chương|Mục) này\s+", re.I)


@dataclass(frozen=True)
class NodeInput:
    id: str
    kind: str  # de_muc | chuong
    path: str
    text: str  # nội dung đưa vào thẻ <phan>


def node_inputs(db: Path) -> Iterator[NodeInput]:
    """Đề mục trước, rồi chương. Văn bản gồm đường dẫn và tên các mục con."""
    con = sqlite3.connect(f"file:{db}?mode=ro&immutable=1", uri=True)
    try:
        kids: dict[str, list[tuple[str, str]]] = {}
        for pid, kind, title in con.execute(
            "SELECT parent_id, kind, title FROM nodes WHERE parent_id IS NOT NULL "
            "ORDER BY parent_id, ordinal"
        ):
            kids.setdefault(pid, []).append((kind, title))
        for kind in ("de_muc", "chuong"):
            for nid, path in con.execute(
                "SELECT id, path FROM nodes WHERE kind = ? ORDER BY rowid", (kind,)
            ):
                children = kids.get(nid, [])
                lines = [f"Đường dẫn: {path}"]
                chapters = [t for k, t in children if k == "chuong"]
                articles = [t for k, t in children if k == "dieu"]
                if chapters:
                    lines.append("Các chương:")
                    lines += [f"- {t}" for t in chapters[:MAX_CHILDREN]]
                if articles:
                    lines.append("Các điều:" if not chapters else "Các điều không thuộc chương:")
                    lines += [f"- {t}" for t in articles[:MAX_CHILDREN]]
                    if len(articles) > MAX_CHILDREN:
                        lines.append(f"- … và {len(articles) - MAX_CHILDREN} điều khác")
                text = "\n".join(lines)
                if len(text) > MAX_INPUT_CHARS:
                    text = text[:MAX_INPUT_CHARS] + "\n- …"
                yield NodeInput(nid, kind, path, text)
    finally:
        con.close()


def parse_summary(raw: str) -> dict[str, Any] | None:
    """Kiểm tra đầu ra của model. Sai dạng thì None."""
    raw = raw.strip()
    if raw.startswith("```"):
        raw = raw.strip("`").removeprefix("json").strip()
    try:
        obj = json.loads(raw)
    except json.JSONDecodeError:
        return None
    if not isinstance(obj, dict):
        return None
    tom_tat = obj.get("tom_tat")
    tu_khoa = obj.get("tu_khoa")
    if not isinstance(tom_tat, str) or not 10 <= len(tom_tat.strip()) <= 600:
        return None
    if not isinstance(tu_khoa, list) or not all(isinstance(x, str) for x in tu_khoa):
        return None
    kws = list(dict.fromkeys(" ".join(x.split()).lower() for x in tu_khoa if x.strip()))
    kws = kws[:10]  # model hay liệt kê quá nhiều: giữ 10 từ khóa đầu
    if len(kws) < 3:
        return None
    text = LEAD_RE.sub("", " ".join(tom_tat.split()))
    return {"tom_tat": text[:1].upper() + text[1:], "tu_khoa": kws}


def ollama_generate(host: str, model: str, timeout: float = 180.0) -> Callable[[str, str], str]:
    client = httpx.Client(base_url=host, timeout=timeout)

    def call(system: str, user: str) -> str:
        r = client.post(
            "/api/chat",
            json={
                "model": model,
                "messages": [
                    {"role": "system", "content": system},
                    {"role": "user", "content": user},
                ],
                "stream": False,
                "format": "json",
                "options": {"temperature": 0, "num_ctx": 4096},
            },
        )
        r.raise_for_status()
        return r.json()["message"]["content"]

    return call


def done_ids(out: Path) -> set[str]:
    if not out.exists():
        return set()
    ids = set()
    for line in out.read_text(encoding="utf-8").splitlines():
        if line.strip():
            ids.add(json.loads(line)["id"])
    return ids


def _one(node: NodeInput, system: str, generate: Callable[[str, str], str], log) -> dict | None:
    user = f"<phan>\n{node.text}\n</phan>"
    for _ in range(2):  # thử lại một lần nếu sai dạng
        try:
            result = parse_summary(generate(system, user))
        except httpx.HTTPError as e:
            log(f"  lỗi gọi Ollama ở {node.id}: {e}")
            result = None
        if result:
            return result
    return None


def summarize(
    db: Path,
    out: Path,
    generate: Callable[[str, str], str],
    model: str,
    limit: int | None = None,
    workers: int = 1,
    log=print,
) -> dict[str, int]:
    """Tóm tắt các nút chưa có trong out, ghi nối tiếp (ngắt giữa chừng thì chạy lại để
    làm tiếp). Trả về thống kê."""
    system = PROMPT_PATH.read_text(encoding="utf-8")
    have = done_ids(out)
    todo = [n for n in node_inputs(db) if n.id not in have]
    if limit is not None:
        todo = todo[:limit]
    out.parent.mkdir(parents=True, exist_ok=True)
    stats = {"da_co": len(have), "moi": 0, "loi": 0}
    lock = threading.Lock()
    t0 = time.monotonic()
    with out.open("a", encoding="utf-8") as f:

        def work(node: NodeInput) -> None:
            result = _one(node, system, generate, log)
            with lock:
                if not result:
                    stats["loi"] += 1
                    log(f"  bỏ qua {node.id}: đầu ra sai dạng")
                    return
                row = {
                    "id": node.id,
                    "kind": node.kind,
                    **result,
                    "model": model,
                    "prompt": PROMPT_NAME,
                    "ngay": datetime.now(UTC).date().isoformat(),
                }
                f.write(json.dumps(row, ensure_ascii=False) + "\n")
                f.flush()
                stats["moi"] += 1
                if stats["moi"] % 50 == 0:
                    rate = stats["moi"] / (time.monotonic() - t0)
                    log(f"  {stats['moi']}/{len(todo)} nút mới ({rate:.2f} nút/giây)")

        with ThreadPoolExecutor(max_workers=workers) as ex:
            list(ex.map(work, todo))
    return stats


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawTextHelpFormatter)
    ap.add_argument("--config", type=Path, default=DEFAULT_CONFIG)
    ap.add_argument("--db", type=Path)
    ap.add_argument("--out", type=Path, default=DEFAULT_OUT)
    ap.add_argument("--model", help="mặc định llm.ollama_model trong config")
    ap.add_argument("--limit", type=int)
    ap.add_argument("--workers", type=int, default=3, help="số request song song tới Ollama")
    args = ap.parse_args(argv)
    with args.config.open("rb") as f:
        cfg = tomllib.load(f)
    db = args.db or ROOT / cfg.get("paths", {}).get("legal_db", "data/legal.db")
    if not db.exists():
        print(f"không có {db}; chạy `make build` trước", file=sys.stderr)
        return 2
    model = args.model or cfg.get("llm", {}).get("ollama_model", "qwen2.5:7b-instruct")
    host = os.environ.get("OLLAMA_HOST", "http://localhost:11434")
    stats = summarize(
        db, args.out, ollama_generate(host, model), model, args.limit, workers=args.workers
    )
    print(f"xong: {stats}; file: {args.out}")
    return 0 if stats["loi"] == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
