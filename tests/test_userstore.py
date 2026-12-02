"""Bộ test hợp đồng cho UserStore: chạy chung cho SQLite và Postgres.

Phần Postgres chỉ chạy khi có `TEST_PG_URL` (CI có service Postgres). Mỗi test Postgres dùng một
schema riêng, tạo bằng db/migrate.py rồi xóa sau khi xong.
"""

from __future__ import annotations

import os
import sqlite3
import uuid
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from engine.userstore import PgUserStore, SqliteUserStore, UserStore, phien_uuid

PG_URL = os.environ.get("TEST_PG_URL", "").strip()
needs_pg = pytest.mark.skipif(not PG_URL, reason="không có TEST_PG_URL")
NOW = datetime(2026, 12, 1, 8, 0, tzinfo=UTC)
SESSION = "6660cf5b-0327-426d-b277-10efc7bd3388"


@pytest.fixture
def pg_schema() -> Iterator[str]:
    """Chuỗi kết nối tới một schema trống, riêng cho test này."""
    import psycopg
    from psycopg.conninfo import make_conninfo

    name = f"t_{uuid.uuid4().hex[:12]}"
    with psycopg.connect(PG_URL, autocommit=True) as con:
        con.execute(f"CREATE SCHEMA {name}")
    try:
        yield make_conninfo(PG_URL, options=f"-c search_path={name}")
    finally:
        with psycopg.connect(PG_URL, autocommit=True) as con:
            con.execute(f"DROP SCHEMA {name} CASCADE")


@pytest.fixture(params=["sqlite", pytest.param("postgres", marks=needs_pg)])
def users(request: pytest.FixtureRequest, tmp_path: Path) -> Iterator[UserStore]:
    if request.param == "sqlite":
        store: UserStore = SqliteUserStore(tmp_path / "user.db")
    else:
        from db.migrate import migrate

        conninfo = request.getfixturevalue("pg_schema")
        migrate(conninfo)
        store = PgUserStore(conninfo)
    yield store
    store.close()


def _ask(users: UserStore, when: datetime, session: str | None = SESSION, q: str = "Hỏi?") -> int:
    return users.log_query(
        q,
        {"loai": "tra_loi", "markdown": "Đáp [1].", "y": [{"trich_dan": ["dieu:r02"]}]},
        [
            {"tool": "tim_kiem", "args": {"query": "hợp đồng"}, "tom_tat": "3 kết quả", "ms": 5},
            {"tool": "doc_dieu", "args": {"ids": ["dieu:r02"]}, "tom_tat": "đọc 1", "ms": 2},
        ],
        session=session,
        model="gemini/m",
        prompt="v2",
        stats={"llm_calls": 2, "tokens_in": 10, "tokens_out": 3, "ms": 40},
        ip_bam="bam1",
        tao_luc=when,
    )


def test_phien_uuid():
    assert phien_uuid(SESSION) == SESSION
    assert phien_uuid(None) is None and phien_uuid("") is None
    demo = phien_uuid("d01")
    assert demo == phien_uuid("d01") != phien_uuid("d02")
    assert str(uuid.UUID(demo)) == demo


def test_log_and_read_query(users: UserStore):
    qid = _ask(users, NOW)
    q = users.get_query(qid)
    assert q is not None
    assert q["noi_dung"] == "Hỏi?" and q["phien_id"] == SESSION
    assert q["tao_luc"] == "2026-12-01T08:00:00+00:00"
    assert q["tra_loi"]["y"][0]["trich_dan"] == ["dieu:r02"]
    assert (q["model"], q["prompt"], q["so_lan_goi"], q["token_vao"], q["token_ra"], q["ms"]) == (
        "gemini/m",
        "v2",
        2,
        10,
        3,
        40,
    )
    assert [(b["n"], b["tool"]) for b in q["buoc"]] == [(1, "tim_kiem"), (2, "doc_dieu")]
    assert q["buoc"][0]["tham_so"] == {"query": "hợp đồng"}
    assert q["buoc"][0]["ket_qua_tom_tat"] == "3 kết quả" and q["phan_hoi"] == []
    assert users.get_query(qid + 100) is None
    # Hai câu cùng phiên: một phiên. Câu không có phiên (CLI) vẫn ghi được.
    _ask(users, NOW + timedelta(minutes=1))
    none = users.get_query(_ask(users, NOW, session=None))
    assert none is not None and none["phien_id"] is None
    assert users.counts() == {"phien": 1, "cau_hoi": 3, "buoc": 6, "phan_hoi": 0}


def test_feedback(users: UserStore):
    qid = _ask(users, NOW)
    fid = users.add_feedback(
        qid, False, "thiếu căn cứ", session=SESSION, ly_do=["thieu_can_cu", "khac"], dieu_id="x"
    )
    users.add_feedback(None, True)  # phản hồi không gắn câu hỏi (giao diện cũ)
    fb = users.get_query(qid)["phan_hoi"]
    assert len(fb) == 1 and fb[0]["id"] == fid
    assert fb[0]["dung"] is False and fb[0]["ly_do"] == ["khac", "thieu_can_cu"]
    assert (fb[0]["ghi_chu"], fb[0]["dieu_id"], fb[0]["trang_thai"]) == ("thiếu căn cứ", "x", "moi")
    assert fb[0]["phien_id"] == SESSION
    users.set_trang_thai(fid, "da_xem")
    assert users.get_query(qid)["phan_hoi"][0]["trang_thai"] == "da_xem"
    with pytest.raises(KeyError):
        users.add_feedback(qid + 100, True)
    with pytest.raises(ValueError):
        users.add_feedback(qid, False, ly_do=["vo_ly"])
    with pytest.raises(ValueError):
        users.add_feedback(qid, False, "x" * 2001)
    with pytest.raises(ValueError):
        users.set_trang_thai(fid, "xong")
    with pytest.raises(KeyError):
        users.set_trang_thai(fid + 100, "da_xem")
    assert users.counts()["phan_hoi"] == 2


def test_find_for_import(users: UserStore):
    qid = _ask(users, NOW)
    assert users.find_query(NOW, SESSION, "Hỏi?") == qid
    assert users.find_query(NOW, None, "Hỏi?") is None
    assert users.find_query(NOW + timedelta(seconds=1), SESSION, "Hỏi?") is None
    loose = _ask(users, NOW, session=None, q="Khác?")
    assert users.find_query(NOW, None, "Khác?") == loose
    users.add_feedback(qid, True, tao_luc=NOW)
    assert users.find_feedback(qid, NOW, True) is not None
    assert users.find_feedback(qid, NOW, False) is None
    assert users.find_feedback(None, NOW, True) is None


def test_purge_retention(users: UserStore):
    old = NOW - timedelta(days=100)
    gone = _ask(users, old, session=str(uuid.uuid4()))  # quá hạn, không phản hồi: xóa
    users.add_feedback(gone_fb := _ask(users, old, session="cu-co-phan-hoi"), False, "x")
    kept = _ask(users, old, session="cu-dua-vao-eval")  # quá hạn nhưng đã đưa vào eval: giữ
    fid = users.add_feedback(kept, False, "trích sai", ly_do=["trich_dan_sai"])
    users.set_trang_thai(fid, "dua_vao_eval")
    users.add_feedback(None, True, tao_luc=old)  # phản hồi lẻ quá hạn: xóa
    fresh = _ask(users, NOW - timedelta(days=89))  # còn hạn: giữ nguyên

    res = users.purge(90, now=NOW)
    assert res == {"xoa_cau_hoi": 2, "xoa_phan_hoi": 2, "xoa_phien": 2, "bo_noi_dung": 1}
    assert users.get_query(gone) is None and users.get_query(gone_fb) is None
    k = users.get_query(kept)
    assert k is not None and k["noi_dung"] is None
    assert all(b["tham_so"] is None for b in k["buoc"]) and k["buoc"][0]["tool"] == "tim_kiem"
    assert k["phan_hoi"][0]["ghi_chu"] == "trích sai"
    f = users.get_query(fresh)
    assert f is not None and f["noi_dung"] == "Hỏi?" and f["buoc"][0]["tham_so"]
    assert users.counts() == {"phien": 2, "cau_hoi": 2, "buoc": 4, "phan_hoi": 1}
    # Chạy lại không đổi gì.
    assert not any(users.purge(90, now=NOW).values())


def test_save_feedback_one_per_session(users: UserStore):
    qid = _ask(users, NOW)
    fid, updated = users.save_feedback(qid, SESSION, False, ["sai_noi_dung"], "sai mức phạt")
    assert not updated
    users.set_trang_thai(fid, "da_xem")
    again, updated = users.save_feedback(qid, SESSION, True)  # đổi ý: cập nhật bản cũ
    assert again == fid and updated
    fb = users.get_query(qid)["phan_hoi"]
    assert len(fb) == 1 and fb[0]["dung"] is True and fb[0]["ly_do"] == []
    assert fb[0]["ghi_chu"] is None and fb[0]["cap_nhat_luc"] is not None
    assert fb[0]["trang_thai"] == "moi"  # sửa rồi thì cần xem lại
    # Báo một điều trích sai là phản hồi riêng, mỗi điều một bản.
    d1, _ = users.save_feedback(qid, SESSION, False, ["trich_dan_sai"], dieu_id="dieu:r02")
    d2, up = users.save_feedback(qid, SESSION, False, ["trich_dan_sai"], dieu_id="dieu:r02")
    assert d1 == d2 and up and len(users.get_query(qid)["phan_hoi"]) == 2
    # Đã đưa vào eval thì sửa không làm mất trạng thái.
    users.set_trang_thai(d1, "dua_vao_eval")
    users.save_feedback(qid, SESSION, False, ["trich_dan_sai", "khac"], dieu_id="dieu:r02")
    kept = next(f for f in users.get_query(qid)["phan_hoi"] if f["id"] == d1)
    assert kept["trang_thai"] == "dua_vao_eval" and kept["ly_do"] == ["khac", "trich_dan_sai"]
    with pytest.raises(PermissionError):  # phiên khác không ghi đè được
        users.save_feedback(qid, str(uuid.uuid4()), True)
    with pytest.raises(PermissionError):  # câu không có phiên (CLI)
        users.save_feedback(_ask(users, NOW, session=None), SESSION, True)
    with pytest.raises(KeyError):
        users.save_feedback(qid + 100, SESSION, True)
    with pytest.raises(ValueError):
        users.save_feedback(qid, SESSION, False, ["vo_ly"])


def test_list_feedback_filters(users: UserStore):
    a = _ask(users, NOW, q="Câu A?")
    b = _ask(users, NOW + timedelta(minutes=1), q="Câu B?")
    f1, _ = users.save_feedback(a, SESSION, False, ["trich_dan_sai", "khac"])
    f2, _ = users.save_feedback(b, SESSION, False, ["loi_thoi"])
    f3, _ = users.save_feedback(b, SESSION, True, dieu_id="dieu:r02")
    users.set_trang_thai(f2, "da_xem")
    rows, total = users.list_feedback()
    assert total == 3 and [r["id"] for r in rows] == [f3, f2, f1]
    assert rows[1]["cau_hoi"] == "Câu B?"
    assert [r["id"] for r in users.list_feedback(ly_do="trich_dan_sai")[0]] == [f1]
    assert [r["id"] for r in users.list_feedback(trang_thai="da_xem")[0]] == [f2]
    assert users.list_feedback(ly_do="loi_thoi", trang_thai="moi") == ([], 0)
    page, total = users.list_feedback(limit=1, offset=1)
    assert total == 3 and [r["id"] for r in page] == [f2]


def test_search_and_delete(users: UserStore):
    a = _ask(users, NOW, q="Tôi bị công ty Hòa Bình sa thải 100% lương?")
    b = _ask(users, NOW - timedelta(days=1), q="Thừa kế đất")
    users.save_feedback(a, SESSION, False, ["khac"], "ghi chú")
    assert [q["id"] for q in users.search_queries()] == [a, b]
    assert [q["id"] for q in users.search_queries(chu="công ty hòa")] in ([a], [])  # SQLite: ASCII
    assert [q["id"] for q in users.search_queries(chu="SA THAI")] == []
    assert [q["id"] for q in users.search_queries(chu="sa thải")] == [a]
    assert [q["id"] for q in users.search_queries(chu="100%")] == [a]
    assert users.search_queries(chu="_") == []  # ký tự đại diện của LIKE được thoát
    day = NOW - timedelta(hours=1)
    assert [q["id"] for q in users.search_queries(tu=day, den=NOW + timedelta(hours=1))] == [a]
    assert users.delete_query(a) and not users.delete_query(a)
    assert users.get_query(a) is None
    assert users.counts() == {"phien": 1, "cau_hoi": 1, "buoc": 2, "phan_hoi": 0}


def test_delete_session(users: UserStore):
    other = str(uuid.uuid4())
    a = _ask(users, NOW)
    b = _ask(users, NOW + timedelta(minutes=1))
    keep = _ask(users, NOW, session=other)
    users.save_feedback(a, SESSION, False, ["khac"], "ghi chú")
    users.save_feedback(keep, other, True)
    assert users.delete_session(SESSION) == 2
    assert users.get_query(a) is None and users.get_query(b) is None
    assert users.get_query(keep)["phan_hoi"][0]["dung"] is True
    assert users.counts() == {"phien": 1, "cau_hoi": 1, "buoc": 2, "phan_hoi": 1}
    assert users.delete_session(SESSION) == 0  # chạy lại: không còn gì
    assert users.delete_session("d01") == 0  # mã không phải UUID: đổi theo uuid5 như lúc ghi


def test_activity_and_export(users: UserStore):
    a = _ask(users, NOW)
    b = _ask(users, NOW - timedelta(days=30))
    users.save_feedback(a, SESSION, True)
    f, _ = users.save_feedback(a, SESSION, False, ["trich_dan_sai"], "sai", dieu_id="dieu:r02")
    users.save_feedback(b, SESSION, False, ["loi_thoi"])
    act = users.recent_activity(NOW - timedelta(days=1))
    assert act["cau_hoi"] == [NOW] and act["so_lieu"] == [(2, 10, 3, 40)]
    assert sorted(act["phan_hoi"], key=str) == sorted(
        [(True, [], None), (False, ["trich_dan_sai"], "dieu:r02"), (False, ["loi_thoi"], None)],
        key=str,
    )
    assert users.export_candidates() == []  # chưa ai xem
    users.set_trang_thai(f, "da_xem")
    (c,) = users.export_candidates()
    assert c["id"] == f and c["cau_hoi"] == "Hỏi?" and c["dieu_id"] == "dieu:r02"
    assert c["tra_loi"]["markdown"] == "Đáp [1]." and c["model"] == "gemini/m"


# ----------------------------------------------------------------- chuyển từ logs.db

OLD_LOG_SCHEMA = """
CREATE TABLE queries (id INTEGER PRIMARY KEY, ts TEXT NOT NULL, session TEXT,
  question TEXT NOT NULL, answer TEXT, model TEXT, prompt TEXT, llm_calls INTEGER,
  tokens_in INTEGER, tokens_out INTEGER, ms INTEGER, error TEXT);
CREATE TABLE steps (query_id INTEGER NOT NULL, n INTEGER NOT NULL, tool TEXT NOT NULL, args TEXT,
  result TEXT, ms INTEGER, PRIMARY KEY (query_id, n));
CREATE TABLE feedback (id INTEGER PRIMARY KEY, ts TEXT NOT NULL, query_id INTEGER,
  dung INTEGER NOT NULL, ghi_chu TEXT);
CREATE TABLE llm_usage (day TEXT, provider TEXT, model TEXT, calls INTEGER, tokens_in INTEGER,
  tokens_out INTEGER, PRIMARY KEY (day, provider, model));
"""


OLD_REST = ("m", "v2", 2, 10, 3, 40, None)


def _old_logs(path: Path) -> Path:
    con = sqlite3.connect(path)
    con.executescript(OLD_LOG_SCHEMA)
    con.executemany(
        "INSERT INTO queries VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        [
            (1, "2026-11-28T13:49:06+00:00", SESSION, "Câu 1?", '{"markdown": "Đáp"}', *OLD_REST),
            (2, "2026-11-29T01:00:00+00:00", "d01", "Câu 2?", None, "m", "v2", 1, 5, 1, 9, "lỗi"),
            (3, "2026-11-29T02:00:00+00:00", None, "Câu 3?", "{}", "m", "v2", 1, 1, 1, 1, None),
        ],
    )
    con.executemany(
        "INSERT INTO steps VALUES (?, ?, ?, ?, ?, ?)",
        [
            (1, 1, "tim_kiem", '{"query": "x"}', "3 kết quả", 5),
            (1, 2, "doc_dieu", '{"ids": ["dieu:r02"]}', "đọc 1", 2),
        ],
    )
    con.execute("INSERT INTO feedback VALUES (1, '2026-11-28T14:00:00+00:00', 1, 0, 'sai')")
    con.execute("INSERT INTO llm_usage VALUES ('2026-11-28', 'gemini', 'm', 3, 0, 0)")
    con.commit()
    con.close()
    return path


def test_import_logs_idempotent(users: UserStore, tmp_path: Path):
    from db.import_logs import drop_old_tables, import_logs

    logs = _old_logs(tmp_path / "logs.db")
    first = import_logs(logs, users)
    assert first == {"cau_hoi": 3, "cau_hoi_da_co": 0, "phan_hoi": 1, "phan_hoi_da_co": 0}
    again = import_logs(logs, users)
    assert again == {"cau_hoi": 0, "cau_hoi_da_co": 3, "phan_hoi": 0, "phan_hoi_da_co": 1}
    assert users.counts() == {"phien": 2, "cau_hoi": 3, "buoc": 2, "phan_hoi": 1}

    qid = users.find_query(datetime.fromisoformat("2026-11-28T13:49:06+00:00"), SESSION, "Câu 1?")
    q = users.get_query(qid)
    assert q["tao_luc"] == "2026-11-28T13:49:06+00:00" and q["tra_loi"] == {"markdown": "Đáp"}
    assert [b["tham_so"] for b in q["buoc"]] == [{"query": "x"}, {"ids": ["dieu:r02"]}]
    assert q["phan_hoi"][0]["ghi_chu"] == "sai" and q["phan_hoi"][0]["dung"] is False

    drop_old_tables(logs)
    con = sqlite3.connect(logs)
    left = {r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
    con.close()
    assert left == {"llm_usage"}
    assert import_logs(logs, users)["cau_hoi"] == 0  # không còn bảng cũ: không làm gì


# ----------------------------------------------------------------- migration (chỉ Postgres)


@needs_pg
def test_migrate_once_and_checksum(pg_schema: str, tmp_path: Path):
    import psycopg

    from db.migrate import MIGRATIONS, MigrationError, migrate, pending

    folder = tmp_path / "migrations"
    folder.mkdir()
    (folder / "0001_init.sql").write_bytes((MIGRATIONS / "0001_init.sql").read_bytes())
    assert migrate(pg_schema, folder) == ["0001_init.sql"]
    assert migrate(pg_schema, folder) == []

    (folder / "0002_them.sql").write_text("ALTER TABLE phien ADD COLUMN ghi_chu text;\n")
    with pytest.raises(RuntimeError, match=r"0002_them\.sql"):  # store không mở khi thiếu migration
        PgUserStore(pg_schema, timeout=5, migrations=folder)
    assert migrate(pg_schema, folder) == ["0002_them.sql"]
    with psycopg.connect(pg_schema) as con:
        assert pending(con, folder) == []

    (folder / "0001_init.sql").write_text("-- sửa file đã áp dụng\n")
    with pytest.raises(MigrationError, match=r"0001_init\.sql"):
        migrate(pg_schema, folder)


@needs_pg
def test_pg_store_refuses_without_migration(pg_schema: str):
    with pytest.raises(RuntimeError, match="make migrate"):
        PgUserStore(pg_schema, timeout=5)


def test_sqlite_upgrades_b1_database(tmp_path: Path):
    """data/user.db tạo bởi bản B1 (chưa có cap_nhat_luc) được nâng cấp khi mở."""
    from engine.userstore import SQLITE_SCHEMA

    path = tmp_path / "user.db"
    con = sqlite3.connect(path)
    con.executescript(SQLITE_SCHEMA)
    con.close()
    users = SqliteUserStore(path)
    qid = _ask(users, NOW)
    fid, _ = users.save_feedback(qid, SESSION, True)
    assert users.save_feedback(qid, SESSION, False) == (fid, True)
    users.close()
    con = sqlite3.connect(path)
    assert con.execute("PRAGMA user_version").fetchone()[0] == 2
    con.close()
    SqliteUserStore(path).close()  # mở lại không nâng cấp lần nữa
