"""Chuyển một lần `queries`, `steps`, `feedback` cũ trong data/logs.db sang UserStore.

    uv run python -m db.import_logs              # chép (Postgres nếu có USER_DB_URL, không thì
                                                 # data/user.db)
    uv run python -m db.import_logs --xoa-cu     # chép xong thì xóa ba bảng cũ khỏi logs.db

Chạy lại không tạo bản trùng: câu hỏi đã có (cùng thời điểm, phiên, nội dung) thì bỏ qua, phản hồi
cũng vậy (cùng câu hỏi, thời điểm, đúng/sai).
"""

from __future__ import annotations

import argparse
import json
import sqlite3
import sys
from datetime import datetime
from pathlib import Path
from typing import Any

from engine.userstore import UserStore, phien_uuid

ROOT = Path(__file__).resolve().parent.parent
OLD_TABLES = ("steps", "feedback", "queries")


def _tables(con: sqlite3.Connection) -> set[str]:
    return {r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}


def _json(v: str | None) -> Any:
    if v is None:
        return None
    try:
        return json.loads(v)
    except ValueError:
        return v


def import_logs(logs_path: Path, users: UserStore) -> dict[str, int]:
    """Trả về số câu hỏi và phản hồi đã chép, đã có sẵn (bỏ qua)."""
    out = {"cau_hoi": 0, "cau_hoi_da_co": 0, "phan_hoi": 0, "phan_hoi_da_co": 0}
    if not logs_path.exists():
        return out
    con = sqlite3.connect(f"file:{logs_path}?mode=ro", uri=True)
    try:
        have = _tables(con)
        if "queries" not in have:
            return out
        steps: dict[int, list[dict[str, Any]]] = {}
        if "steps" in have:
            for qid, tool, args, result, ms in con.execute(
                "SELECT query_id, tool, args, result, ms FROM steps ORDER BY query_id, n"
            ):
                steps.setdefault(qid, []).append(
                    {"tool": tool, "args": _json(args), "tom_tat": result, "ms": ms}
                )
        new_id: dict[int, int] = {}
        rows = con.execute(
            "SELECT id, ts, session, question, answer, model, prompt, llm_calls, tokens_in, "
            "tokens_out, ms, error FROM queries ORDER BY id"
        ).fetchall()
        for qid, ts, session, question, answer, model, prompt, calls, t_in, t_out, ms, err in rows:
            when = datetime.fromisoformat(ts)
            found = users.find_query(when, phien_uuid(session), question)
            if found is not None:
                new_id[qid] = found
                out["cau_hoi_da_co"] += 1
                continue
            new_id[qid] = users.log_query(
                question,
                _json(answer),
                steps.get(qid, []),
                session=session,
                model=model,
                prompt=prompt,
                stats={"llm_calls": calls, "tokens_in": t_in, "tokens_out": t_out, "ms": ms},
                error=err,
                tao_luc=when,
            )
            out["cau_hoi"] += 1
        if "feedback" in have:
            for ts, qid, dung, ghi_chu in con.execute(
                "SELECT ts, query_id, dung, ghi_chu FROM feedback ORDER BY id"
            ):
                when = datetime.fromisoformat(ts)
                target = new_id.get(qid) if qid is not None else None
                if users.find_feedback(target, when, bool(dung)) is not None:
                    out["phan_hoi_da_co"] += 1
                    continue
                users.add_feedback(target, bool(dung), ghi_chu, tao_luc=when)
                out["phan_hoi"] += 1
    finally:
        con.close()
    return out


def drop_old_tables(logs_path: Path) -> None:
    con = sqlite3.connect(logs_path)
    try:
        for t in OLD_TABLES:
            con.execute(f"DROP TABLE IF EXISTS {t}")
        con.commit()
        con.execute("VACUUM")
    finally:
        con.close()


def main(argv: list[str] | None = None) -> int:
    from agent.llm import load_dotenv
    from agent.loop import load_config
    from engine.userstore import open_user_store

    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--logs", type=Path, help="mặc định [paths] logs_db")
    ap.add_argument("--xoa-cu", action="store_true", help="chép xong thì xóa bảng cũ khỏi logs.db")
    args = ap.parse_args(argv)

    load_dotenv()
    cfg = load_config()
    logs = args.logs or ROOT / cfg.get("paths", {}).get("logs_db", "data/logs.db")
    users = open_user_store(cfg)
    try:
        res = import_logs(logs, users)
        print(f"{users.kind}: " + ", ".join(f"{k} {v}" for k, v in res.items()))
        if args.xoa_cu and logs.exists():
            drop_old_tables(logs)
            print(f"đã xóa {', '.join(OLD_TABLES)} khỏi {logs}")
    finally:
        users.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
