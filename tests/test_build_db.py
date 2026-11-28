"""build_db phần pháp điển, chạy trên tests/fixtures/build (không cần dữ liệu thật)."""

from __future__ import annotations

import json
import sqlite3
from datetime import date
from pathlib import Path

import pytest

from engine.search import bo_dau
from ingest.phapdien import DieuIndex, RefItem, load_tables, parse_related_note, resolve
from pipeline import build_db
from pipeline.build_db import Expect, build
from tests.conftest import REVISION, read_jsonl

TODAY = date(2026, 7, 21)
EXPECT = Expect(chu_de=2, de_muc=3, dieu=12)


@pytest.fixture
def built(fake_phapdien_hf: Path, tmp_path: Path):
    out = tmp_path / "legal.db"
    ok, report_path = build(
        fake_phapdien_hf,
        REVISION,
        out,
        tmp_path / "reports",
        EXPECT,
        today=TODAY,
        log=lambda *_: None,
    )
    assert ok
    con = sqlite3.connect(out)
    yield con, json.loads(report_path.read_text(encoding="utf-8")), report_path
    con.close()


def _edges(con: sqlite3.Connection) -> dict[tuple[str, str], dict]:
    rows = con.execute("SELECT src, dst, note FROM edges WHERE type = 'LIEN_QUAN'").fetchall()
    return {(s.removeprefix("dieu:"), d.removeprefix("dieu:")): json.loads(n) for s, d, n in rows}


# --------------------------------------------------------------------------- cây


def test_counts_and_checks(built):
    con, report, _ = built
    kinds = dict(con.execute("SELECT kind, count(*) FROM nodes GROUP BY kind").fetchall())
    assert kinds == {"chu_de": 2, "de_muc": 3, "chuong": 4, "dieu": 12}
    assert report["so_nut"] == {"chu_de": 2, "de_muc": 3, "chuong": 4, "dieu": 12, "tong": 21}
    assert all(c["dat"] for c in report["kiem_tra"])
    assert report["dat"] is True


def test_topic_and_subject_ids(built):
    con, _, _ = built
    rows = con.execute(
        "SELECT id, parent_id, ordinal, number FROM nodes WHERE kind IN ('chu_de','de_muc') "
        "ORDER BY id"
    ).fetchall()
    assert rows == [
        ("cd:1", None, 1, "1"),
        ("cd:2", None, 2, "2"),
        ("dm:s1", "cd:1", 1, "1"),
        ("dm:s2", "cd:1", 2, "2"),
        ("dm:s3", "cd:2", 1, "1"),
    ]


def test_chapters_same_roman_numeral_are_distinct(built):
    con, _, _ = built
    rows = con.execute(
        "SELECT id, ordinal, number, title FROM nodes WHERE parent_id = 'dm:s1' ORDER BY ordinal"
    ).fetchall()
    assert rows == [
        ("ch:s1:1", 1, "I", "Chương I - QUY ĐỊNH CHUNG"),
        ("ch:s1:2", 2, "II", "Chương II - GIAO KẾT HỢP ĐỒNG"),
        ("ch:s1:3", 3, "II", "Chương II - ĐIỀU KHOẢN THI HÀNH"),
    ]
    # r06 và r07 nằm ở hai shard khác nhau nhưng vẫn cùng chương, đúng thứ tự.
    kids = con.execute("SELECT id FROM nodes WHERE parent_id = 'ch:s1:3' ORDER BY ordinal")
    assert [r[0] for r in kids] == ["dieu:r06", "dieu:r07"]


def test_dieu_without_chapter_hangs_under_subject(built):
    con, report, _ = built
    kids = con.execute("SELECT id, ordinal FROM nodes WHERE parent_id = 'dm:s2' ORDER BY ordinal")
    assert kids.fetchall() == [("dieu:r08", 1), ("dieu:r09", 2), ("dieu:r12", 3)]
    assert report["du_lieu"]["dieu_khong_co_chuong"] == 3


def test_duplicate_article_ids_are_kept(built):
    con, report, _ = built
    rows = con.execute(
        "SELECT id, title FROM nodes WHERE number = 'Điều 1.1.TT.1.1' ORDER BY id"
    ).fetchall()
    assert rows == [
        ("dieu:r04", "Điều 1.1.TT.1.1. Hiệu lực thi hành"),
        ("dieu:r05", "Điều 1.1.TT.1.1. Phạm vi áp dụng"),
    ]
    dup = report["du_lieu"]["article_id_trung"]
    assert dup == {"so_khoa": 4, "so_dong": 8, "so_khoa_trung_trong_cung_de_muc": 2}


def test_path_matches_recursive_ancestors(built):
    con, _, _ = built
    for node_id, path in con.execute("SELECT id, path FROM nodes WHERE kind = 'dieu'").fetchall():
        titles = con.execute(
            """
            WITH RECURSIVE up(id, parent_id, title, depth) AS (
              SELECT id, parent_id, title, 0 FROM nodes WHERE id = ?
              UNION ALL
              SELECT n.id, n.parent_id, n.title, up.depth + 1
              FROM nodes n JOIN up ON n.id = up.parent_id
            )
            SELECT title FROM up ORDER BY depth DESC
            """,
            (node_id,),
        ).fetchall()
        assert " > ".join(t for (t,) in titles) == path
    path = con.execute("SELECT path FROM nodes WHERE id = 'dieu:r04'").fetchone()[0]
    assert path == (
        "Dân sự > Hợp đồng > Chương II - GIAO KẾT HỢP ĐỒNG > Điều 1.1.TT.1.1. Hiệu lực thi hành"
    )


def test_dieu_columns(built):
    con, _, _ = built
    row = con.execute(
        "SELECT content, source_note, related_note, source_url FROM nodes WHERE id = 'dieu:r09'"
    ).fetchone()
    assert row == (
        "Người thừa kế được nhận quyền sử dụng đất.",
        "(Điều 1 Luật số 1/2020/QH14 )",
        "(Điều này có nội dung liên quan đến Điều 1.1.LQ.3. Giao kết )",
        "https://phapdien.example/s2#r09",
    )


def test_meta(built):
    con, _, _ = built
    meta = dict(con.execute("SELECT key, value FROM meta").fetchall())
    assert meta["hf_revision_phapdien"] == REVISION
    assert meta["schema_version"] == build_db.SCHEMA_VERSION
    assert {"build_commit", "built_at"} <= meta.keys()


# --------------------------------------------------------------------------- LIEN_QUAN


def test_lien_quan_edges(built):
    con, _, _ = built
    edges = _edges(con)
    assert {k: v["cach"] for k, v in edges.items()} == {
        ("r01", "r02"): "duy_nhat",
        ("r01", "r04"): "tieu_de",  # hai điều 1.1.TT.1.1 cùng đề mục, tên tách được
        ("r01", "r08"): "duy_nhat",  # tên có ";" không bị cắt
        ("r03", "r09"): "cung_chu_de",  # ứng viên ở s2 (cùng chủ đề) và s3
        ("r08", "r02"): "duy_nhat",
        ("r09", "r03"): "duy_nhat",
        ("r10", "r11"): "cung_de_muc",  # ứng viên ở s3 (cùng đề mục) và s2
    }
    assert edges[("r08", "r02")]["pham_vi"] == "chuong"
    assert edges[("r09", "r03")].get("tieu_de_lech") is True
    assert ("r01", "r01") not in edges  # tự tham chiếu


def test_lien_quan_report(built):
    _, report, _ = built
    lq = report["lien_quan"]
    assert lq["ghi_chu"] == 7
    assert lq["phan_giai"] == {"duy_nhat": 4, "tieu_de": 1, "cung_de_muc": 1, "cung_chu_de": 1}
    assert lq["tu_tham_chieu"] == 1
    assert lq["ngoai_phap_dien"] == 1
    assert lq["muc_rong"] == 1
    assert lq["tieu_de_lech"] == 1
    assert lq["khong_phan_giai"] == {
        "tong": 5,
        "khong_tim_thay": 1,
        "mo_ho": 1,
        "chuong_muc": 2,
        "khong_phan_tich": 1,
    }
    assert report["so_canh"] == {"LIEN_QUAN": 7, "tong": 7}

    detail = {(d["src"], d["ly_do"]): d for d in report["khong_phan_giai_chi_tiet"]}
    assert detail[("r01", "mo_ho")]["ung_vien"] == ["r06", "r07"]
    assert detail[("r01", "mo_ho")]["muc"] == "Điều 1.1.NĐ.1.1. Phạm vi"
    assert detail[("r01", "khong_tim_thay")]["muc"] == "Điều 9.9.LQ.9. Không có"
    assert detail[("r11", "sai_khung")]["muc"] == "Ghi chú không đúng khung"
    assert detail[("r12", "chuong_muc")]["muc"] == "Mục 2. Đăng ký"


def test_parse_related_note():
    note = parse_related_note(
        "(Điều này có nội dung liên quan đến Điều 15.3.LQ.7. Thẩm quyền ; "
        "Điều 37.5.LQ.269. Cấp trích lục bản án; giao, gửi bản án ; "
        "Điều 12. Nơi cư trú của Luật 81/2006/QH11 ; Điều 1.3.QĐ.1.2. ; "
        "Mục 4 CHẾ ĐỘ TỬ TUẤT ; của )"
    )
    assert note is not None and note.pham_vi == "dieu"
    assert [(i.kind, i.article_id, i.rest) for i in note.items] == [
        ("phap_dien", "Điều 15.3.LQ.7", "Thẩm quyền"),
        ("phap_dien", "Điều 37.5.LQ.269", "Cấp trích lục bản án; giao, gửi bản án"),
        ("ngoai_phap_dien", None, ""),
        ("phap_dien", "Điều 1.3.QĐ.1.2", ""),
        ("chuong_muc", None, ""),
        ("rong", None, ""),
    ]
    assert parse_related_note("(Tiểu mục này có nội dung liên quan đến Điều 1.1.NĐ.2.3a. X )")
    assert parse_related_note("không đúng khung") is None
    assert parse_related_note(None) is None


def test_resolve_self_reference_with_duplicate_prefers_same_subject(fake_phapdien_hf: Path):
    t = load_tables(fake_phapdien_hf, REVISION)
    index = DieuIndex(t.documents)
    # r09 (s2) trỏ tới "Điều 1.3.LQ.1": ứng viên là chính nó (s2) và r10 (s3) → chính nó.
    item = RefItem(
        "Điều 1.3.LQ.1. Quyền sử dụng đất", "phap_dien", "Điều 1.3.LQ.1", "Quyền sử dụng đất"
    )
    assert resolve(item, index.by_record["r09"], index).status == "tu_tham_chieu"


# --------------------------------------------------------------------------- FTS


def test_fts_dieu_with_diacritics(built):
    con, _, _ = built
    rows = con.execute(
        "SELECT n.id FROM fts_dieu JOIN nodes n ON n.rowid = fts_dieu.rowid "
        "WHERE fts_dieu MATCH '{title content} : \"hợp đồng\"' ORDER BY n.id"
    ).fetchall()
    assert [r[0] for r in rows] == ["dieu:r01", "dieu:r02", "dieu:r03"]
    # Giữ dấu: "hop dong" không khớp bảng có dấu.
    assert con.execute("SELECT count(*) FROM fts_dieu WHERE fts_dieu MATCH 'hop'").fetchone() == (
        0,
    )


def test_fts_dieu_rowids_match_nodes(built):
    con, _, _ = built
    n_fts = con.execute("SELECT count(*) FROM fts_dieu").fetchone()[0]
    assert n_fts == 12
    bad = con.execute(
        "SELECT count(*) FROM fts_dieu f JOIN nodes n ON n.rowid = f.rowid "
        "WHERE n.kind != 'dieu' OR n.title != f.title"
    ).fetchone()[0]
    assert bad == 0


def test_fts_dieu_kd_without_diacritics(built):
    con, _, _ = built

    def kd(q: str) -> list[str]:
        rows = con.execute(
            "SELECT node_id FROM fts_dieu_kd WHERE fts_dieu_kd MATCH ? ORDER BY node_id", (q,)
        )
        return [r[0] for r in rows]

    assert kd('"hop dong"') == ["dieu:r01", "dieu:r02", "dieu:r03"]
    assert kd('"dat dai"') == ["dieu:r11", "dieu:r12"]  # đ → d, cả tên và nội dung
    assert kd('"giai thich tu ngu"') == ["dieu:r02"]


def test_bo_dau():
    assert bo_dau("Đất đai, Hợp ĐỒNG lao động") == "dat dai, hop dong lao dong"
    assert bo_dau("Thừa kế; người thừa kế") == "thua ke; nguoi thua ke"
    assert bo_dau("") == ""


# --------------------------------------------------------------------------- báo cáo và CLI


def test_report_file_and_keys(built):
    _, report, report_path = built
    assert report_path.name == "build-2026-07-21.json"
    assert {
        "built_at",
        "build_commit",
        "hf_revision_phapdien",
        "so_nut",
        "so_canh",
        "kiem_tra",
        "du_lieu",
        "lien_quan",
        "khong_phan_giai_chi_tiet",
    } <= report.keys()
    missing = report["du_lieu"]["chu_de_thieu_trong_ontology"]
    assert missing == [
        {"topic_id": "t2", "number": 2, "title": "Đất đai", "so_de_muc": 1, "so_dieu": 2}
    ]
    assert "5 nút = 2 chủ đề + 3 đề mục" in report["du_lieu"]["giai_thich_so_nut_cay"]


def test_failed_check_keeps_old_db(fake_phapdien_hf: Path, tmp_path: Path):
    out = tmp_path / "legal.db"
    out.write_bytes(b"db cu")
    ok, report_path = build(
        fake_phapdien_hf,
        REVISION,
        out,
        tmp_path / "reports",
        Expect(chu_de=42, de_muc=3, dieu=12),
        today=TODAY,
        log=lambda *_: None,
    )
    assert not ok
    assert out.read_bytes() == b"db cu"
    report = json.loads(report_path.read_text(encoding="utf-8"))
    assert report["dat"] is False
    failed = [c for c in report["kiem_tra"] if not c["dat"]]
    assert failed == [
        {"ten": "so_chu_de", "mong_doi": 42, "thuc_te": 2, "so_sanh": "==", "dat": False}
    ]


def _config(tmp_path: Path, expect_chu_de: int) -> Path:
    cfg = tmp_path / "config.toml"
    cfg.write_text(
        f"""
[paths]
legal_db = "{tmp_path / "out" / "legal.db"}"

[build.phapdien]
expect_chu_de = {expect_chu_de}
expect_de_muc = 3
expect_dieu = 12

[datasets.phapdien]
repo_id = "tmquan/phapdien-moj-gov-vn"
revision = "{REVISION}"
""",
        encoding="utf-8",
    )
    return cfg


def test_main_exit_codes(fake_phapdien_hf: Path, tmp_path: Path, capsys):
    args = ["--hf-dir", str(fake_phapdien_hf), "--report-dir", str(tmp_path / "reports")]
    assert build_db.main(["--config", str(_config(tmp_path, 2)), *args]) == 0
    assert (tmp_path / "out" / "legal.db").exists()
    assert build_db.main(["--config", str(_config(tmp_path, 43)), *args]) == 1
    assert build_db.main(["--config", str(_config(tmp_path, 2)), "--hf-dir", str(tmp_path)]) == 2
    assert "make ingest" in capsys.readouterr().err


def test_fixture_is_consistent():
    # Thứ tự dòng trong fixture: các điều của một đề mục liền nhau, như bộ thật.
    seen: list[str] = []
    for d in read_jsonl("build/documents.jsonl"):
        if not seen or seen[-1] != d["subject_id"]:
            assert d["subject_id"] not in seen
            seen.append(d["subject_id"])
