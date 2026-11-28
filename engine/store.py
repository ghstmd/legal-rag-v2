"""Truy cập SQLite: legal.db (chỉ đọc lúc chạy) và logs.db (ghi được).

legal.db mở bằng `mode=ro&immutable=1`: không khóa, đọc nhanh. Dựng lại dữ liệu thì khởi
động lại server. Mỗi luồng có kết nối riêng (FastAPI chạy hàm đồng bộ trong threadpool).
"""

from __future__ import annotations

import json
import sqlite3
import threading
from collections.abc import Iterable, Iterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

NODE_FIELDS = (
    "id",
    "parent_id",
    "kind",
    "ordinal",
    "number",
    "title",
    "content",
    "source_note",
    "related_note",
    "summary",
    "source_url",
    "path",
)
DOC_FIELDS = (
    "id",
    "so_hieu",
    "so_hieu_khoa",
    "loai",
    "co_quan",
    "title",
    "ngay_ban_hanh",
    "ngay_hieu_luc",
    "tinh_trang",
    "url",
)


class Store:
    """Đọc legal.db."""

    def __init__(self, path: Path | str):
        self.path = Path(path)
        if not self.path.exists():
            raise FileNotFoundError(f"không có {self.path}; chạy `make build` trước")
        self._local = threading.local()

    @property
    def con(self) -> sqlite3.Connection:
        con = getattr(self._local, "con", None)
        if con is None:
            con = sqlite3.connect(
                f"file:{self.path}?mode=ro&immutable=1", uri=True, check_same_thread=False
            )
            con.row_factory = sqlite3.Row
            self._local.con = con
        return con

    def close(self) -> None:
        con = getattr(self._local, "con", None)
        if con is not None:
            con.close()
            self._local.con = None

    # ----------------------------------------------------------------- meta

    def meta(self) -> dict[str, str]:
        return {r["key"]: r["value"] for r in self.con.execute("SELECT key, value FROM meta")}

    # ----------------------------------------------------------------- nút

    def node(self, node_id: str) -> dict[str, Any] | None:
        r = self.con.execute(
            f"SELECT {', '.join(NODE_FIELDS)} FROM nodes WHERE id = ?", (node_id,)
        ).fetchone()
        return dict(r) if r else None

    def nodes(self, ids: Iterable[str]) -> list[dict[str, Any]]:
        """Các nút theo đúng thứ tự ids; id không có thì bỏ."""
        ids = list(ids)
        if not ids:
            return []
        q = f"SELECT {', '.join(NODE_FIELDS)} FROM nodes WHERE id IN ({','.join('?' * len(ids))})"
        found = {r["id"]: dict(r) for r in self.con.execute(q, ids)}
        return [found[i] for i in ids if i in found]

    def children(self, node_id: str | None) -> list[dict[str, Any]]:
        """Nút con theo thứ tự; None là các chủ đề."""
        q = (
            "SELECT n.id, n.kind, n.number, n.title, n.summary, n.ordinal, "
            "(SELECT count(*) FROM nodes c WHERE c.parent_id = n.id) AS so_con "
            "FROM nodes n WHERE "
        )
        if node_id is None:
            rows = self.con.execute(q + "n.parent_id IS NULL ORDER BY n.ordinal")
        else:
            rows = self.con.execute(q + "n.parent_id = ? ORDER BY n.ordinal", (node_id,))
        return [dict(r) for r in rows]

    def iter_tree(self) -> Iterator[tuple[str, str | None, str, int, str | None, str]]:
        """(id, parent_id, kind, ordinal, number, title) của mọi nút, theo rowid."""
        yield from self.con.execute(
            "SELECT id, parent_id, kind, ordinal, number, title FROM nodes ORDER BY rowid"
        )

    # ----------------------------------------------------------------- văn bản

    def document(self, doc_id: str) -> dict[str, Any] | None:
        r = self.con.execute(
            f"SELECT {', '.join(DOC_FIELDS)}, length(noi_dung_md) AS do_dai FROM documents "
            "WHERE id = ?",
            (doc_id,),
        ).fetchone()
        return dict(r) if r else None

    def documents_by_key(self, key: str) -> list[dict[str, Any]]:
        rows = self.con.execute(
            f"SELECT {', '.join(DOC_FIELDS)} FROM documents WHERE so_hieu_khoa = ?", (key,)
        )
        return [dict(r) for r in rows]

    def document_text(self, doc_id: str) -> str | None:
        r = self.con.execute("SELECT noi_dung_md FROM documents WHERE id = ?", (doc_id,)).fetchone()
        return r[0] if r else None

    def iter_documents(self) -> Iterator[dict[str, Any]]:
        for r in self.con.execute(f"SELECT {', '.join(DOC_FIELDS)} FROM documents"):
            yield dict(r)

    # ----------------------------------------------------------------- cạnh

    def iter_edges(self) -> Iterator[tuple[str, str, str, dict[str, Any]]]:
        for src, dst, ty, note in self.con.execute("SELECT src, dst, type, note FROM edges"):
            yield src, dst, ty, json.loads(note) if note else {}


# --------------------------------------------------------------------------- logs.db

LOG_SCHEMA = """
CREATE TABLE IF NOT EXISTS queries (
  id          INTEGER PRIMARY KEY,
  ts          TEXT NOT NULL,
  session     TEXT,
  question    TEXT NOT NULL,
  answer      TEXT,              -- JSON câu trả lời đã render
  model       TEXT,
  prompt      TEXT,              -- phiên bản prompt
  llm_calls   INTEGER,
  tokens_in   INTEGER,
  tokens_out  INTEGER,
  ms          INTEGER,
  error       TEXT
);
CREATE TABLE IF NOT EXISTS steps (
  query_id    INTEGER NOT NULL REFERENCES queries(id),
  n           INTEGER NOT NULL,
  tool        TEXT NOT NULL,
  args        TEXT,
  result      TEXT,              -- tóm tắt kết quả, không lưu toàn bộ
  ms          INTEGER,
  PRIMARY KEY (query_id, n)
);
CREATE TABLE IF NOT EXISTS feedback (
  id          INTEGER PRIMARY KEY,
  ts          TEXT NOT NULL,
  query_id    INTEGER,
  dung        INTEGER NOT NULL,  -- 1 đúng, 0 sai
  ghi_chu     TEXT
);
CREATE TABLE IF NOT EXISTS llm_usage (
  day         TEXT NOT NULL,     -- ngày theo giờ Thái Bình Dương (mốc reset của Gemini)
  provider    TEXT NOT NULL,
  model       TEXT NOT NULL,
  calls       INTEGER NOT NULL DEFAULT 0,
  tokens_in   INTEGER NOT NULL DEFAULT 0,
  tokens_out  INTEGER NOT NULL DEFAULT 0,
  PRIMARY KEY (day, provider, model)
);
CREATE TABLE IF NOT EXISTS llm_cache (
  key         TEXT PRIMARY KEY,
  response    TEXT NOT NULL,
  ts          TEXT NOT NULL
);
"""


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


class LogStore:
    """Ghi logs.db. Một kết nối, có khóa: lượng ghi nhỏ."""

    def __init__(self, path: Path | str):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        self._con = sqlite3.connect(self.path, check_same_thread=False)
        self._con.execute("PRAGMA journal_mode = WAL")
        self._con.executescript(LOG_SCHEMA)

    def close(self) -> None:
        self._con.close()

    def _exec(self, sql: str, params: Iterable[Any] = ()) -> sqlite3.Cursor:
        with self._lock:
            cur = self._con.execute(sql, tuple(params))
            self._con.commit()
            return cur

    # ----------------------------------------------------------------- truy vấn

    def log_query(
        self,
        question: str,
        answer: dict[str, Any] | None,
        steps: list[dict[str, Any]],
        session: str | None = None,
        model: str | None = None,
        prompt: str | None = None,
        stats: dict[str, Any] | None = None,
        error: str | None = None,
    ) -> int:
        stats = stats or {}
        with self._lock:
            cur = self._con.execute(
                "INSERT INTO queries (ts, session, question, answer, model, prompt, llm_calls, "
                "tokens_in, tokens_out, ms, error) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    _now(),
                    session,
                    question,
                    json.dumps(answer, ensure_ascii=False) if answer is not None else None,
                    model,
                    prompt,
                    stats.get("llm_calls"),
                    stats.get("tokens_in"),
                    stats.get("tokens_out"),
                    stats.get("ms"),
                    error,
                ),
            )
            qid = int(cur.lastrowid or 0)
            self._con.executemany(
                "INSERT INTO steps (query_id, n, tool, args, result, ms) VALUES (?, ?, ?, ?, ?, ?)",
                [
                    (
                        qid,
                        i,
                        s.get("tool", ""),
                        json.dumps(s.get("args"), ensure_ascii=False),
                        (s.get("tom_tat") or "")[:2000],
                        s.get("ms"),
                    )
                    for i, s in enumerate(steps, 1)
                ],
            )
            self._con.commit()
            return qid

    def add_feedback(self, query_id: int | None, dung: bool, ghi_chu: str | None = None) -> int:
        cur = self._exec(
            "INSERT INTO feedback (ts, query_id, dung, ghi_chu) VALUES (?, ?, ?, ?)",
            (_now(), query_id, int(dung), ghi_chu),
        )
        return int(cur.lastrowid or 0)

    # ----------------------------------------------------------------- lượt gọi LLM

    def add_usage(
        self, day: str, provider: str, model: str, tokens_in: int, tokens_out: int
    ) -> None:
        self._exec(
            "INSERT INTO llm_usage (day, provider, model, calls, tokens_in, tokens_out) "
            "VALUES (?, ?, ?, 1, ?, ?) ON CONFLICT (day, provider, model) DO UPDATE SET "
            "calls = calls + 1, tokens_in = tokens_in + excluded.tokens_in, "
            "tokens_out = tokens_out + excluded.tokens_out",
            (day, provider, model, tokens_in, tokens_out),
        )

    def usage(self, day: str, provider: str | None = None) -> dict[str, int]:
        """Số lượt gọi trong ngày theo model."""
        q = "SELECT model, calls FROM llm_usage WHERE day = ?"
        params: list[Any] = [day]
        if provider:
            q += " AND provider = ?"
            params.append(provider)
        with self._lock:
            return {m: c for m, c in self._con.execute(q, params)}

    # ----------------------------------------------------------------- cache

    def cache_get(self, key: str) -> str | None:
        with self._lock:
            r = self._con.execute("SELECT response FROM llm_cache WHERE key = ?", (key,)).fetchone()
        return r[0] if r else None

    def cache_put(self, key: str, response: str) -> None:
        self._exec(
            "INSERT OR REPLACE INTO llm_cache (key, response, ts) VALUES (?, ?, ?)",
            (key, response, _now()),
        )
