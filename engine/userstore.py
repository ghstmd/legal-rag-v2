"""Dữ liệu do người dùng tạo ra: phiên, câu hỏi, các bước tool, phản hồi.

Hai bản cài đặt có cùng hành vi (cùng một bộ test hợp đồng, tests/test_userstore.py):

- `PgUserStore`: Postgres, chuỗi kết nối `USER_DB_URL` trong .env, schema do `db/migrate.py`
  quản lý.
- `SqliteUserStore`: `data/user.db`, dùng khi không có `USER_DB_URL` để `make serve` và test chạy
  được mà không cần Docker.

API và agent chỉ gọi qua `UserStore`. SQL viết tay, dùng chung cho hai bản (tham số `%s`); mỗi bản
chỉ lo kết nối và cách đổi kiểu (uuid, jsonb, mảng, thời gian).
"""

from __future__ import annotations

import json
import os
import sqlite3
import threading
import uuid
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, Protocol

ROOT = Path(__file__).resolve().parent.parent

LY_DO = frozenset(
    {"trich_dan_sai", "thieu_can_cu", "sai_noi_dung", "loi_thoi", "khong_hieu_cau_hoi", "khac"}
)
TRANG_THAI = ("moi", "da_xem", "dua_vao_eval", "bo_qua")
GHI_CHU_MAX = 2000
_SESSION_NS = uuid.UUID("5b0f8f3e-2a51-4c1e-9d3a-6c1b7e0a4f21")

QUERY_FIELDS = (
    "id",
    "phien_id",
    "tao_luc",
    "noi_dung",
    "tra_loi",
    "model",
    "prompt",
    "so_lan_goi",
    "token_vao",
    "token_ra",
    "ms",
    "loi",
)
FEEDBACK_FIELDS = (
    "id",
    "cau_hoi_id",
    "phien_id",
    "tao_luc",
    "dung",
    "ly_do",
    "dieu_id",
    "ghi_chu",
    "trang_thai",
    "cap_nhat_luc",
)


def phien_uuid(session: str | None) -> str | None:
    """Mã phiên của giao diện là UUID; mã khác (demo, "anon") đổi thành UUID cố định theo tên."""
    if not session:
        return None
    try:
        return str(uuid.UUID(session))
    except ValueError:
        return str(uuid.uuid5(_SESSION_NS, session))


def _now() -> datetime:
    return datetime.now(UTC)


class UserStore(Protocol):
    kind: str  # "postgres" | "sqlite"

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
        ip_bam: str | None = None,
        tao_luc: datetime | None = None,
    ) -> int: ...

    def add_feedback(
        self,
        query_id: int | None,
        dung: bool,
        ghi_chu: str | None = None,
        session: str | None = None,
        ly_do: Sequence[str] = (),
        dieu_id: str | None = None,
        tao_luc: datetime | None = None,
    ) -> int: ...

    def save_feedback(
        self,
        query_id: int,
        session: str,
        dung: bool,
        ly_do: Sequence[str] = (),
        ghi_chu: str | None = None,
        dieu_id: str | None = None,
    ) -> tuple[int, bool]: ...

    def set_trang_thai(self, phan_hoi_id: int, trang_thai: str) -> None: ...

    def list_feedback(
        self,
        ly_do: str | None = None,
        trang_thai: str | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> tuple[list[dict[str, Any]], int]: ...

    def search_queries(
        self,
        tu: datetime | None = None,
        den: datetime | None = None,
        chu: str | None = None,
        limit: int = 50,
    ) -> list[dict[str, Any]]: ...

    def delete_query(self, query_id: int) -> bool: ...

    def delete_session(self, session: str) -> int: ...

    def recent_activity(self, since: datetime) -> dict[str, list[Any]]: ...

    def export_candidates(self) -> list[dict[str, Any]]: ...

    def get_query(self, query_id: int) -> dict[str, Any] | None: ...

    def find_query(self, tao_luc: datetime, phien_id: str | None, noi_dung: str) -> int | None: ...

    def find_feedback(
        self, cau_hoi_id: int | None, tao_luc: datetime, dung: bool
    ) -> int | None: ...

    def purge(self, han_luu_ngay: int, now: datetime | None = None) -> dict[str, int]: ...

    def counts(self) -> dict[str, int]: ...

    def close(self) -> None: ...


class _SqlUserStore:
    """Phần dùng chung. Lớp con cài `_tx` và các hàm đổi kiểu."""

    kind = ""

    # ------------------------------------------------------------- lớp con cài đặt

    @contextmanager
    def _tx(self) -> Iterator[Any]:
        raise NotImplementedError
        yield

    def _uuid(self, v: str | None) -> Any:
        return v

    def _json(self, v: Any) -> Any:
        return None if v is None else json.dumps(v, ensure_ascii=False)

    def _arr(self, v: Sequence[str]) -> Any:
        return json.dumps(list(v), ensure_ascii=False)

    def _ts(self, v: datetime) -> Any:
        return v.astimezone(UTC).isoformat(timespec="microseconds")

    def _load_json(self, v: Any) -> Any:
        return json.loads(v) if isinstance(v, str) else v

    def _load_arr(self, v: Any) -> list[str]:
        return json.loads(v) if isinstance(v, str) else list(v or [])

    def _load_ts(self, v: Any) -> str:
        dt = datetime.fromisoformat(v) if isinstance(v, str) else v
        return dt.astimezone(UTC).isoformat(timespec="seconds")

    def _ly_do_has(self, col: str) -> str:
        """Điều kiện SQL: mảng lý do `col` có chứa tham số."""
        raise NotImplementedError

    def _ilike(self, col: str) -> str:
        """Điều kiện SQL: `col` khớp mẫu LIKE (tham số), không phân biệt hoa thường."""
        raise NotImplementedError

    # ------------------------------------------------------------- ghi

    def _ensure_phien(self, cur: Any, pid: str, ts: datetime, ip_bam: str | None) -> None:
        cur.execute(
            "INSERT INTO phien (id, tao_luc, ip_bam) VALUES (%s, %s, %s) "
            "ON CONFLICT (id) DO NOTHING",
            (self._uuid(pid), self._ts(ts), ip_bam),
        )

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
        ip_bam: str | None = None,
        tao_luc: datetime | None = None,
    ) -> int:
        stats = stats or {}
        ts = tao_luc or _now()
        pid = phien_uuid(session)
        with self._tx() as cur:
            if pid:
                self._ensure_phien(cur, pid, ts, ip_bam)
            cur.execute(
                "INSERT INTO cau_hoi (phien_id, tao_luc, noi_dung, tra_loi, model, prompt, "
                "so_lan_goi, token_vao, token_ra, ms, loi) "
                "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s) RETURNING id",
                (
                    self._uuid(pid),
                    self._ts(ts),
                    question,
                    self._json(answer),
                    model,
                    prompt,
                    stats.get("llm_calls"),
                    stats.get("tokens_in"),
                    stats.get("tokens_out"),
                    stats.get("ms"),
                    error,
                ),
            )
            qid = int(cur.fetchone()[0])
            if steps:
                cur.executemany(
                    "INSERT INTO buoc (cau_hoi_id, n, tool, tham_so, ket_qua_tom_tat, ms) "
                    "VALUES (%s, %s, %s, %s, %s, %s)",
                    [
                        (
                            qid,
                            i,
                            s.get("tool", ""),
                            self._json(s.get("args")),
                            (s.get("tom_tat") or "")[:2000],
                            s.get("ms"),
                        )
                        for i, s in enumerate(steps, 1)
                    ],
                )
        return qid

    def add_feedback(
        self,
        query_id: int | None,
        dung: bool,
        ghi_chu: str | None = None,
        session: str | None = None,
        ly_do: Sequence[str] = (),
        dieu_id: str | None = None,
        tao_luc: datetime | None = None,
    ) -> int:
        self._check_feedback(ly_do, ghi_chu)
        ts = tao_luc or _now()
        pid = phien_uuid(session)
        with self._tx() as cur:
            if query_id is not None:
                cur.execute("SELECT 1 FROM cau_hoi WHERE id = %s", (query_id,))
                if cur.fetchone() is None:
                    raise KeyError(query_id)
            if pid:
                self._ensure_phien(cur, pid, ts, None)
            cur.execute(
                "INSERT INTO phan_hoi (cau_hoi_id, phien_id, tao_luc, dung, ly_do, dieu_id, "
                "ghi_chu) VALUES (%s, %s, %s, %s, %s, %s, %s) RETURNING id",
                (
                    query_id,
                    self._uuid(pid),
                    self._ts(ts),
                    bool(dung),
                    self._arr(sorted(set(ly_do))),
                    dieu_id,
                    ghi_chu,
                ),
            )
            return int(cur.fetchone()[0])

    @staticmethod
    def _check_feedback(ly_do: Sequence[str], ghi_chu: str | None) -> None:
        bad = set(ly_do) - LY_DO
        if bad:
            raise ValueError(f"ly_do không hợp lệ: {', '.join(sorted(bad))}")
        if ghi_chu is not None and len(ghi_chu) > GHI_CHU_MAX:
            raise ValueError(f"ghi_chu tối đa {GHI_CHU_MAX} ký tự")

    def save_feedback(
        self,
        query_id: int,
        session: str,
        dung: bool,
        ly_do: Sequence[str] = (),
        ghi_chu: str | None = None,
        dieu_id: str | None = None,
    ) -> tuple[int, bool]:
        """Phản hồi từ giao diện: mỗi phiên một bản cho mỗi câu hỏi (và mỗi điều).

        Chỉ phiên đã hỏi câu đó mới được gửi. Gửi lại thì cập nhật bản cũ và đưa về `moi` để
        được xem lại, trừ khi đã đưa vào eval. Trả về (id, có phải cập nhật không).
        KeyError: không có câu hỏi. PermissionError: câu hỏi của phiên khác.
        """
        self._check_feedback(ly_do, ghi_chu)
        pid = phien_uuid(session)
        ts = _now()
        with self._tx() as cur:
            cur.execute("SELECT phien_id FROM cau_hoi WHERE id = %s", (query_id,))
            row = cur.fetchone()
            if row is None:
                raise KeyError(query_id)
            if pid is None or row[0] is None or str(row[0]) != pid:
                raise PermissionError(query_id)
            cur.execute(
                "SELECT id FROM phan_hoi WHERE cau_hoi_id = %s AND phien_id = %s "
                "AND coalesce(dieu_id, '') = %s",
                (query_id, self._uuid(pid), dieu_id or ""),
            )
            old = cur.fetchone()
            reasons = self._arr(sorted(set(ly_do)))
            if old is not None:
                cur.execute(
                    "UPDATE phan_hoi SET dung = %s, ly_do = %s, ghi_chu = %s, cap_nhat_luc = %s, "
                    "trang_thai = CASE WHEN trang_thai = 'dua_vao_eval' THEN trang_thai "
                    "ELSE 'moi' END WHERE id = %s",
                    (bool(dung), reasons, ghi_chu, self._ts(ts), old[0]),
                )
                return int(old[0]), True
            cur.execute(
                "INSERT INTO phan_hoi (cau_hoi_id, phien_id, tao_luc, dung, ly_do, dieu_id, "
                "ghi_chu) VALUES (%s, %s, %s, %s, %s, %s, %s) RETURNING id",
                (query_id, self._uuid(pid), self._ts(ts), bool(dung), reasons, dieu_id, ghi_chu),
            )
            return int(cur.fetchone()[0]), False

    def set_trang_thai(self, phan_hoi_id: int, trang_thai: str) -> None:
        if trang_thai not in TRANG_THAI:
            raise ValueError(f"trang_thai không hợp lệ: {trang_thai}")
        with self._tx() as cur:
            cur.execute(
                "UPDATE phan_hoi SET trang_thai = %s WHERE id = %s", (trang_thai, phan_hoi_id)
            )
            if cur.rowcount == 0:
                raise KeyError(phan_hoi_id)

    # ------------------------------------------------------------- đọc

    def get_query(self, query_id: int) -> dict[str, Any] | None:
        """Câu hỏi kèm các bước và phản hồi. Thời gian dạng ISO 8601 theo UTC."""
        with self._tx() as cur:
            cur.execute(f"SELECT {', '.join(QUERY_FIELDS)} FROM cau_hoi WHERE id = %s", (query_id,))
            row = cur.fetchone()
            if row is None:
                return None
            q = dict(zip(QUERY_FIELDS, row, strict=True))
            cur.execute(
                "SELECT n, tool, tham_so, ket_qua_tom_tat, ms FROM buoc "
                "WHERE cau_hoi_id = %s ORDER BY n",
                (query_id,),
            )
            steps = cur.fetchall()
            cur.execute(
                f"SELECT {', '.join(FEEDBACK_FIELDS)} FROM phan_hoi WHERE cau_hoi_id = %s "
                "ORDER BY id",
                (query_id,),
            )
            fbs = cur.fetchall()
        q["phien_id"] = None if q["phien_id"] is None else str(q["phien_id"])
        q["tao_luc"] = self._load_ts(q["tao_luc"])
        q["tra_loi"] = self._load_json(q["tra_loi"])
        q["buoc"] = [
            {
                "n": n,
                "tool": tool,
                "tham_so": self._load_json(args),
                "ket_qua_tom_tat": res,
                "ms": ms,
            }
            for n, tool, args, res, ms in steps
        ]
        q["phan_hoi"] = [self._feedback_row(r) for r in fbs]
        return q

    def _feedback_row(self, row: Sequence[Any]) -> dict[str, Any]:
        f = dict(zip(FEEDBACK_FIELDS, row, strict=True))
        f["phien_id"] = None if f["phien_id"] is None else str(f["phien_id"])
        f["tao_luc"] = self._load_ts(f["tao_luc"])
        f["dung"] = bool(f["dung"])
        f["ly_do"] = self._load_arr(f["ly_do"])
        if f["cap_nhat_luc"] is not None:
            f["cap_nhat_luc"] = self._load_ts(f["cap_nhat_luc"])
        return f

    # ------------------------------------------------------------- quản trị

    def list_feedback(
        self,
        ly_do: str | None = None,
        trang_thai: str | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> tuple[list[dict[str, Any]], int]:
        """Phản hồi mới nhất trước, kèm đầu câu hỏi. Trả về (một trang, tổng số khớp lọc)."""
        where, params = ["1 = 1"], []
        if ly_do:
            where.append(self._ly_do_has("p.ly_do"))
            params.append(ly_do)
        if trang_thai:
            where.append("p.trang_thai = %s")
            params.append(trang_thai)
        cond = " AND ".join(where)
        cols = ", ".join(f"p.{c}" for c in FEEDBACK_FIELDS)
        with self._tx() as cur:
            cur.execute(f"SELECT count(*) FROM phan_hoi p WHERE {cond}", params)
            total = int(cur.fetchone()[0])
            cur.execute(
                f"SELECT {cols}, c.noi_dung FROM phan_hoi p LEFT JOIN cau_hoi c "
                f"ON c.id = p.cau_hoi_id WHERE {cond} ORDER BY p.id DESC LIMIT %s OFFSET %s",
                [*params, limit, offset],
            )
            rows = cur.fetchall()
        out = []
        for r in rows:
            f = self._feedback_row(r[: len(FEEDBACK_FIELDS)])
            f["cau_hoi"] = r[len(FEEDBACK_FIELDS)]
            out.append(f)
        return out, total

    def search_queries(
        self,
        tu: datetime | None = None,
        den: datetime | None = None,
        chu: str | None = None,
        limit: int = 50,
    ) -> list[dict[str, Any]]:
        """Tìm câu hỏi theo khoảng thời gian [tu, den) và đoạn chữ trong câu (để xử lý xin xóa)."""
        where, params = ["1 = 1"], []
        if tu is not None:
            where.append("tao_luc >= %s")
            params.append(self._ts(tu))
        if den is not None:
            where.append("tao_luc < %s")
            params.append(self._ts(den))
        if chu:
            esc = chu.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
            where.append(self._ilike("noi_dung"))
            params.append(f"%{esc}%")
        with self._tx() as cur:
            cur.execute(
                "SELECT id, phien_id, tao_luc, noi_dung, model, loi FROM cau_hoi "
                f"WHERE {' AND '.join(where)} ORDER BY tao_luc DESC, id DESC LIMIT %s",
                [*params, limit],
            )
            rows = cur.fetchall()
        return [
            {
                "id": i,
                "phien_id": None if p is None else str(p),
                "tao_luc": self._load_ts(t),
                "noi_dung": n,
                "model": m,
                "loi": e,
            }
            for i, p, t, n, m, e in rows
        ]

    def delete_query(self, query_id: int) -> bool:
        """Xóa hẳn một câu hỏi cùng các bước và phản hồi của nó (khi người dùng xin xóa)."""
        with self._tx() as cur:
            cur.execute("DELETE FROM buoc WHERE cau_hoi_id = %s", (query_id,))
            cur.execute("DELETE FROM phan_hoi WHERE cau_hoi_id = %s", (query_id,))
            cur.execute("DELETE FROM cau_hoi WHERE id = %s", (query_id,))
            return cur.rowcount > 0

    def delete_session(self, session: str) -> int:
        """Xóa mọi câu hỏi, bước, phản hồi của một phiên (một hội thoại) và chính phiên đó.

        Người dùng tự xóa hội thoại từ giao diện. Trả về số câu hỏi đã xóa.
        """
        pid = self._uuid(phien_uuid(session))
        if pid is None:
            return 0
        mine = "SELECT id FROM cau_hoi WHERE phien_id = %s"
        with self._tx() as cur:
            cur.execute(f"DELETE FROM buoc WHERE cau_hoi_id IN ({mine})", (pid,))
            cur.execute(
                f"DELETE FROM phan_hoi WHERE phien_id = %s OR cau_hoi_id IN ({mine})", (pid, pid)
            )
            cur.execute("DELETE FROM cau_hoi WHERE phien_id = %s", (pid,))
            n = cur.rowcount
            cur.execute("DELETE FROM phien WHERE id = %s", (pid,))
            return n

    def recent_activity(self, since: datetime) -> dict[str, list[Any]]:
        """Dữ liệu thô cho thống kê: thời điểm và số liệu các câu hỏi, (đúng, lý do, điều) của
        phản hồi."""
        with self._tx() as cur:
            cur.execute(
                "SELECT tao_luc, so_lan_goi, token_vao, token_ra, ms FROM cau_hoi "
                "WHERE tao_luc >= %s",
                (self._ts(since),),
            )
            rows = cur.fetchall()
            cur.execute(
                "SELECT dung, ly_do, dieu_id FROM phan_hoi WHERE tao_luc >= %s",
                (self._ts(since),),
            )
            fbs = cur.fetchall()
        return {
            "cau_hoi": [datetime.fromisoformat(self._load_ts(r[0])) for r in rows],
            # (số lượt LLM, token vào, token ra, ms) của từng câu, có thể thiếu (None)
            "so_lieu": [tuple(r[1:]) for r in rows],
            "phan_hoi": [(bool(d), self._load_arr(ly), dieu) for d, ly, dieu in fbs],
        }

    def export_candidates(self) -> list[dict[str, Any]]:
        """Phản hồi đã xem và báo sai, kèm câu hỏi và câu trả lời, để người duyệt làm câu eval."""
        cols = ", ".join(f"p.{c}" for c in FEEDBACK_FIELDS)
        with self._tx() as cur:
            cur.execute(
                f"SELECT {cols}, c.noi_dung, c.tra_loi, c.model, c.prompt FROM phan_hoi p "
                "JOIN cau_hoi c ON c.id = p.cau_hoi_id "
                "WHERE p.trang_thai = 'da_xem' AND p.dung = %s AND c.noi_dung IS NOT NULL "
                "ORDER BY p.id",
                (False,),
            )
            rows = cur.fetchall()
        out = []
        n = len(FEEDBACK_FIELDS)
        for r in rows:
            f = self._feedback_row(r[:n])
            f["cau_hoi"], f["tra_loi"] = r[n], self._load_json(r[n + 1])
            f["model"], f["prompt"] = r[n + 2], r[n + 3]
            out.append(f)
        return out

    def find_query(self, tao_luc: datetime, phien_id: str | None, noi_dung: str) -> int | None:
        with self._tx() as cur:
            cur.execute(
                "SELECT id FROM cau_hoi WHERE tao_luc = %s AND noi_dung = %s "
                "AND phien_id IS NOT DISTINCT FROM %s ORDER BY id LIMIT 1",
                (self._ts(tao_luc), noi_dung, self._uuid(phien_id)),
            )
            row = cur.fetchone()
        return int(row[0]) if row else None

    def find_feedback(self, cau_hoi_id: int | None, tao_luc: datetime, dung: bool) -> int | None:
        with self._tx() as cur:
            cur.execute(
                "SELECT id FROM phan_hoi WHERE tao_luc = %s AND dung = %s "
                "AND cau_hoi_id IS NOT DISTINCT FROM %s ORDER BY id LIMIT 1",
                (self._ts(tao_luc), bool(dung), cau_hoi_id),
            )
            row = cur.fetchone()
        return int(row[0]) if row else None

    def counts(self) -> dict[str, int]:
        out = {}
        with self._tx() as cur:
            for table in ("phien", "cau_hoi", "buoc", "phan_hoi"):
                cur.execute(f"SELECT count(*) FROM {table}")
                out[table] = int(cur.fetchone()[0])
        return out

    # ------------------------------------------------------------- hạn lưu

    def purge(self, han_luu_ngay: int, now: datetime | None = None) -> dict[str, int]:
        """Xóa câu hỏi cũ hơn `han_luu_ngay` ngày, cùng các bước và phản hồi của nó.

        Câu có phản hồi đã đưa vào eval (`dua_vao_eval`) thì giữ lại, nhưng xóa nội dung câu hỏi
        gốc và tham số các bước (bản đã ẩn danh nằm trong eval/datasets). Phiên cũ không còn gì
        thì xóa; phiên cũ còn giữ thì bỏ IP đã băm.
        """
        cutoff = self._ts((now or _now()) - timedelta(days=han_luu_ngay))
        keep = (
            "SELECT cau_hoi_id FROM phan_hoi "
            "WHERE trang_thai = 'dua_vao_eval' AND cau_hoi_id IS NOT NULL"
        )
        old_kept = f"SELECT id FROM cau_hoi WHERE tao_luc < %s AND id IN ({keep})"
        old_gone = f"SELECT id FROM cau_hoi WHERE tao_luc < %s AND id NOT IN ({keep})"
        with self._tx() as cur:
            cur.execute(
                f"UPDATE cau_hoi SET noi_dung = NULL WHERE noi_dung IS NOT NULL AND id IN "
                f"({old_kept})",
                (cutoff,),
            )
            an = cur.rowcount
            cur.execute(
                f"UPDATE buoc SET tham_so = NULL WHERE tham_so IS NOT NULL AND cau_hoi_id IN "
                f"({old_kept})",
                (cutoff,),
            )
            # Xóa tường minh thay vì dựa vào ON DELETE CASCADE, để SQLite và Postgres giống nhau.
            cur.execute(f"DELETE FROM buoc WHERE cau_hoi_id IN ({old_gone})", (cutoff,))
            cur.execute(f"DELETE FROM phan_hoi WHERE cau_hoi_id IN ({old_gone})", (cutoff,))
            fb = cur.rowcount
            cur.execute(f"DELETE FROM cau_hoi WHERE id IN ({old_gone})", (cutoff,))
            xoa = cur.rowcount
            cur.execute(
                "DELETE FROM phan_hoi WHERE cau_hoi_id IS NULL AND tao_luc < %s "
                "AND trang_thai <> 'dua_vao_eval'",
                (cutoff,),
            )
            fb += cur.rowcount
            cur.execute(
                "DELETE FROM phien WHERE tao_luc < %s "
                "AND NOT EXISTS (SELECT 1 FROM cau_hoi WHERE cau_hoi.phien_id = phien.id) "
                "AND NOT EXISTS (SELECT 1 FROM phan_hoi WHERE phan_hoi.phien_id = phien.id)",
                (cutoff,),
            )
            phien = cur.rowcount
            cur.execute(
                "UPDATE phien SET ip_bam = NULL WHERE tao_luc < %s AND ip_bam IS NOT NULL",
                (cutoff,),
            )
        return {"xoa_cau_hoi": xoa, "xoa_phan_hoi": fb, "xoa_phien": phien, "bo_noi_dung": an}


# ----------------------------------------------------------------- SQLite

SQLITE_SCHEMA = """
CREATE TABLE IF NOT EXISTS phien (
  id       TEXT PRIMARY KEY,
  tao_luc  TEXT NOT NULL,
  ip_bam   TEXT
);
CREATE INDEX IF NOT EXISTS phien_tao_luc ON phien (tao_luc);
CREATE TABLE IF NOT EXISTS cau_hoi (
  id          INTEGER PRIMARY KEY,
  phien_id    TEXT REFERENCES phien (id) ON DELETE SET NULL,
  tao_luc     TEXT NOT NULL,
  noi_dung    TEXT,
  tra_loi     TEXT,
  model       TEXT,
  prompt      TEXT,
  so_lan_goi  INTEGER,
  token_vao   INTEGER,
  token_ra    INTEGER,
  ms          INTEGER,
  loi         TEXT
);
CREATE INDEX IF NOT EXISTS cau_hoi_tao_luc ON cau_hoi (tao_luc);
CREATE INDEX IF NOT EXISTS cau_hoi_phien ON cau_hoi (phien_id);
CREATE TABLE IF NOT EXISTS buoc (
  cau_hoi_id       INTEGER NOT NULL REFERENCES cau_hoi (id) ON DELETE CASCADE,
  n                INTEGER NOT NULL,
  tool             TEXT NOT NULL,
  tham_so          TEXT,
  ket_qua_tom_tat  TEXT,
  ms               INTEGER,
  PRIMARY KEY (cau_hoi_id, n)
);
CREATE TABLE IF NOT EXISTS phan_hoi (
  id          INTEGER PRIMARY KEY,
  cau_hoi_id  INTEGER REFERENCES cau_hoi (id) ON DELETE CASCADE,
  phien_id    TEXT REFERENCES phien (id) ON DELETE SET NULL,
  tao_luc     TEXT NOT NULL,
  dung        INTEGER NOT NULL,
  ly_do       TEXT NOT NULL DEFAULT '[]',
  dieu_id     TEXT,
  ghi_chu     TEXT CHECK (length(ghi_chu) <= 2000),
  trang_thai  TEXT NOT NULL DEFAULT 'moi'
              CHECK (trang_thai IN ('moi', 'da_xem', 'dua_vao_eval', 'bo_qua'))
);
CREATE INDEX IF NOT EXISTS phan_hoi_tao_luc ON phan_hoi (tao_luc);
CREATE INDEX IF NOT EXISTS phan_hoi_trang_thai ON phan_hoi (trang_thai);
CREATE INDEX IF NOT EXISTS phan_hoi_cau_hoi ON phan_hoi (cau_hoi_id);
"""


class _SqliteCursor:
    """Cho SQL dùng chung (`%s`) chạy trên sqlite3 (`?`)."""

    def __init__(self, cur: sqlite3.Cursor):
        self._cur = cur

    def execute(self, sql: str, params: Sequence[Any] = ()) -> _SqliteCursor:
        self._cur.execute(sql.replace("%s", "?"), tuple(params))
        return self

    def executemany(self, sql: str, rows: Sequence[Sequence[Any]]) -> None:
        self._cur.executemany(sql.replace("%s", "?"), rows)

    def fetchone(self) -> Any:
        return self._cur.fetchone()

    def fetchall(self) -> list[Any]:
        return self._cur.fetchall()

    @property
    def rowcount(self) -> int:
        return self._cur.rowcount


# Cùng nội dung với db/migrations/0002_*.sql. Phiên bản lưu trong PRAGMA user_version.
SQLITE_UPGRADES = [
    SQLITE_SCHEMA,
    """
ALTER TABLE phan_hoi ADD COLUMN cap_nhat_luc TEXT;
CREATE UNIQUE INDEX phan_hoi_moi_phien ON phan_hoi (cau_hoi_id, phien_id, coalesce(dieu_id, ''))
  WHERE cau_hoi_id IS NOT NULL AND phien_id IS NOT NULL;
""",
]


class SqliteUserStore(_SqlUserStore):
    """`data/user.db`: một kết nối có khóa, giống logs.db."""

    kind = "sqlite"

    def __init__(self, path: Path | str):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        self._con = sqlite3.connect(self.path, check_same_thread=False)
        self._con.execute("PRAGMA journal_mode = WAL")
        self._con.execute("PRAGMA foreign_keys = ON")
        version = self._con.execute("PRAGMA user_version").fetchone()[0]
        for i, script in enumerate(SQLITE_UPGRADES[version:], version + 1):
            self._con.executescript(f"BEGIN;\n{script}\nPRAGMA user_version = {i};\nCOMMIT;")

    @contextmanager
    def _tx(self) -> Iterator[_SqliteCursor]:
        with self._lock:
            try:
                yield _SqliteCursor(self._con.cursor())
                self._con.commit()
            except BaseException:
                self._con.rollback()
                raise

    def _ly_do_has(self, col: str) -> str:
        return f"EXISTS (SELECT 1 FROM json_each({col}) WHERE value = %s)"

    def _ilike(self, col: str) -> str:
        return f"{col} LIKE %s ESCAPE '\\'"  # chỉ không phân biệt hoa thường với chữ ASCII

    def close(self) -> None:
        self._con.close()


# ----------------------------------------------------------------- Postgres


class PgUserStore(_SqlUserStore):
    """Postgres qua psycopg 3 và connection pool. Schema phải mới nhất (`make migrate`)."""

    kind = "postgres"

    def __init__(
        self,
        conninfo: str,
        max_size: int = 4,
        timeout: float = 10.0,
        migrations: Path | None = None,
    ):
        from psycopg_pool import ConnectionPool

        from db.migrate import MIGRATIONS, pending

        self._pool = ConnectionPool(
            conninfo, min_size=1, max_size=max_size, timeout=timeout, open=False, name="user_db"
        )
        try:
            self._pool.open(wait=True, timeout=timeout)
            with self._pool.connection() as con:
                todo = pending(con, migrations or MIGRATIONS)
        except BaseException:
            self._pool.close()
            raise
        if todo:
            self._pool.close()
            raise RuntimeError(
                f"Postgres chưa áp dụng migration {', '.join(todo)}: chạy make migrate"
            )

    @contextmanager
    def _tx(self) -> Iterator[Any]:
        with self._pool.connection() as con, con.cursor() as cur:
            yield cur

    def _uuid(self, v: str | None) -> Any:
        return None if v is None else uuid.UUID(v)

    def _json(self, v: Any) -> Any:
        from psycopg.types.json import Jsonb

        return None if v is None else Jsonb(v)

    def _arr(self, v: Sequence[str]) -> Any:
        return list(v)

    def _ts(self, v: datetime) -> Any:
        return v.astimezone(UTC)

    def _ly_do_has(self, col: str) -> str:
        return f"%s = ANY({col})"

    def _ilike(self, col: str) -> str:
        return f"{col} ILIKE %s ESCAPE '\\'"

    def close(self) -> None:
        self._pool.close()


def open_user_store(cfg: dict[str, Any]) -> UserStore:
    """Postgres nếu có `USER_DB_URL`, không thì SQLite ở `[paths] user_db`."""
    url = os.environ.get("USER_DB_URL", "").strip()
    if url:
        try:
            return PgUserStore(url)
        except Exception as e:
            raise RuntimeError(
                f"không mở được Postgres (USER_DB_URL): {e}. Bật bằng make pg, rồi make migrate"
            ) from e
    return SqliteUserStore(ROOT / cfg.get("paths", {}).get("user_db", "data/user.db"))
