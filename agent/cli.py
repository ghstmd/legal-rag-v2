"""Hỏi thử ở terminal.

python -m agent.cli ask "Người lao động bị sa thải trong trường hợp nào?"
python -m agent.cli ask --provider ollama "…"      # đổi nhà cung cấp cho lần chạy này
python -m agent.cli ask --json "…"                  # in toàn bộ kết quả JSON
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from agent.llm import load_dotenv
from agent.loop import build_agent, load_config
from engine.graph import Graph
from engine.store import LogStore, Store
from engine.userstore import open_user_store
from ingest.download import ROOT


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawTextHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    ask = sub.add_parser("ask", help="hỏi một câu")
    ask.add_argument("question")
    ask.add_argument("--config", type=Path)
    ask.add_argument("--provider", choices=["gemini", "claude", "ollama"])
    ask.add_argument("--json", action="store_true")
    args = ap.parse_args(argv)

    cfg = load_config(args.config)
    if args.provider:
        cfg.setdefault("llm", {})["provider"] = args.provider
    paths = cfg.get("paths", {})
    store = Store(ROOT / paths.get("legal_db", "data/legal.db"))
    logs = LogStore(ROOT / paths.get("logs_db", "data/logs.db"))
    graph = Graph.load(store)
    agent = build_agent(cfg, store, graph, logs=logs)

    def emit(name: str, data: dict) -> None:
        if name == "buoc":
            print(
                f"… {data['tool']} {json.dumps(data['args'], ensure_ascii=False)}", file=sys.stderr
            )
        elif name == "buoc_xong":
            print(f"  → {data['tom_tat']} ({data['ms']} ms)", file=sys.stderr)

    res = agent.answer(args.question, emit=emit)
    load_dotenv()
    users = open_user_store(cfg)
    users.log_query(
        args.question,
        res,
        res["buoc"],
        model=res["model"],
        prompt=res["prompt"],
        stats=res["thong_ke"],
        error=res["loi"],
    )
    users.close()
    if args.json:
        print(json.dumps(res, ensure_ascii=False, indent=2))
    else:
        print(res["markdown"])
        print(f"\n[{res['model']} · {res['thong_ke']}]", file=sys.stderr)
    return 0 if not res["loi"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
