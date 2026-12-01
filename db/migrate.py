"""Áp dụng db/migrations/NNNN_*.sql vào Postgres (dữ liệu người dùng), theo thứ tự tên file.

    uv run python -m db.migrate        # hoặc: make migrate (đọc USER_DB_URL trong .env)

Mỗi file chạy trong một transaction và được ghi vào bảng `schema_migrations` kèm SHA-256. File đã
áp dụng mà bị sửa thì dừng lại: đổi schema chỉ bằng file migration mới.
"""

from __future__ import annotations

import hashlib
import os
import re
import sys
from pathlib import Path

import psycopg

MIGRATIONS = Path(__file__).resolve().parent / "migrations"
_NAME_RE = re.compile(r"^\d{4}_[a-z0-9_]+\.sql$")
_LOCK_ID = 7_340_201  # khóa advisory: hai tiến trình cùng migrate thì một bên chờ

SCHEMA_MIGRATIONS = """
CREATE TABLE IF NOT EXISTS schema_migrations (
  version     text PRIMARY KEY,
  checksum    text NOT NULL,
  ap_dung_luc timestamptz NOT NULL DEFAULT now()
)
"""


class MigrationError(RuntimeError):
    pass


def migration_files(folder: Path = MIGRATIONS) -> list[Path]:
    files = sorted(p for p in folder.glob("*.sql"))
    bad = [p.name for p in files if not _NAME_RE.match(p.name)]
    if bad:
        raise MigrationError(f"tên file migration sai dạng NNNN_ten.sql: {', '.join(bad)}")
    return files


def _checksum(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _applied(con: psycopg.Connection) -> dict[str, str]:
    exists = con.execute("SELECT to_regclass('schema_migrations') IS NOT NULL").fetchone()
    if not exists or not exists[0]:
        return {}
    return dict(con.execute("SELECT version, checksum FROM schema_migrations").fetchall())


def pending(con: psycopg.Connection, folder: Path = MIGRATIONS) -> list[str]:
    """Các file chưa áp dụng. Báo lỗi nếu file đã áp dụng bị sửa."""
    done = _applied(con)
    out = []
    for f in migration_files(folder):
        if f.name not in done:
            out.append(f.name)
        elif done[f.name] != _checksum(f):
            raise MigrationError(
                f"{f.name} đã áp dụng nhưng nội dung đã đổi; hãy thêm file migration mới"
            )
    return out


def migrate(conninfo: str, folder: Path = MIGRATIONS) -> list[str]:
    """Áp dụng các file còn thiếu, trả về tên các file vừa áp dụng."""
    applied: list[str] = []
    with psycopg.connect(conninfo, autocommit=True) as con:
        con.execute(SCHEMA_MIGRATIONS)
        con.execute("SELECT pg_advisory_lock(%s)", (_LOCK_ID,))
        try:
            todo = set(pending(con, folder))
            for f in migration_files(folder):
                if f.name not in todo:
                    continue
                with con.transaction():
                    con.execute(f.read_text(encoding="utf-8"))
                    con.execute(
                        "INSERT INTO schema_migrations (version, checksum) VALUES (%s, %s)",
                        (f.name, _checksum(f)),
                    )
                applied.append(f.name)
        finally:
            con.execute("SELECT pg_advisory_unlock(%s)", (_LOCK_ID,))
    return applied


def main() -> int:
    from agent.llm import load_dotenv

    load_dotenv()
    url = os.environ.get("USER_DB_URL", "").strip()
    if not url:
        print("thiếu USER_DB_URL trong .env (xem .env.example)", file=sys.stderr)
        return 2
    try:
        done = migrate(url)
    except (MigrationError, psycopg.Error) as e:
        print(f"lỗi: {e}", file=sys.stderr)
        return 1
    print("đã áp dụng: " + ", ".join(done) if done else "schema đã mới nhất")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
