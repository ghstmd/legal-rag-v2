"""Phần vbpl của build_db, chạy trên tests/fixtures/build (không cần dữ liệu thật)."""

from __future__ import annotations

import json
import sqlite3
from datetime import date
from pathlib import Path

import pytest

from ingest.vbpl import (
    DocMention,
    VbIndex,
    VbMeta,
    clean_status,
    effect_relations,
    extract_date,
    extract_title,
    header_relations,
    iso_date,
    number_from_text,
    number_key,
    parse_external_item,
    parse_source_note,
)
from pipeline import build_db
from pipeline.build_db import Expect, build
from tests.conftest import REVISION, VBPL_REVISION

TODAY = date(2026, 7, 21)


# --------------------------------------------------------------------------- số hiệu


@pytest.mark.parametrize(
    ("head", "number"),
    [
        ("Số:\n 128/2025/QĐ-UBND\nHưng Yên, ngày 29", "128/2025/QĐ-UBND"),
        ("Số: 19/2017 / TT -BGTVT\nHà Nội, ngày 06", "19/2017/TT-BGTVT"),
        ("Số: 1 45/2020 /N Đ -CP\nHà Nội, ngày", "145/2020/NĐ-CP"),
        ("S ố: 58/2017/NĐ-CP\nHà Nội", "58/2017/NĐ-CP"),
        ("Luật số: 79/2006/QH\n 11\nHà Nội, ngày", "79/2006/QH11"),
        ("Số: 06/2020/QĐ-TTg\nHà Nội", "06/2020/QĐ-TTg"),
        ("Số: 32/2010/QĐ-UBND\nPhủ Lý, ngày", "32/2010/QĐ-UBND"),
        ("Số: 12/2020/QĐ-UBND Kon Tum, ngày", "12/2020/QĐ-UBND"),
        ("Số: 73-CP\nHà Nội", "73-CP"),
        ("QUYẾT ĐỊNH\nCăn cứ Luật số 1/2020/QH14", None),
    ],
)
def test_number_from_text(head: str, number: str | None):
    assert number_from_text(head) == number


def test_number_key():
    assert number_key("05/2021/TT-BTP") == number_key("5 /2021/TT-BTP") == "5/2021/TT-BTP"
    assert number_key("145/2020/NĐ-CP") == "145/2020/ND-CP"
    assert number_key("06/2020/QĐ-TTg.") == "6/2020/QD-TTG"


# --------------------------------------------------------------------------- ghi chú nguồn


def test_parse_source_note_amendments():
    n = parse_source_note(
        "( Điều 38 Thông tư số 13/2019/TT-BGTVT, có hiệu lực thi hành kể từ ngày 01/06/2019, "
        "có nội dung được sửa đổi, có nội dung được bổ sung bởi Điều 1 Thông tư số "
        "41/2020/TT-BGTVT có hiệu lực thi hành kể từ ngày 15/03/2021; Điều 1 Thông tư số "
        "42/2023/TT-BGTVT có hiệu lực thi hành kể từ ngày 15/02/2024)"
    )
    assert n is not None
    assert (n.main.loai, n.main.so_hieu, n.main.dieu) == ("Thông tư", "13/2019/TT-BGTVT", "38")
    assert [(a.mention.so_hieu, a.mention.dieu, a.types) for a in n.amendments] == [
        ("41/2020/TT-BGTVT", "1", ("SUA_DOI",)),
        ("42/2023/TT-BGTVT", "1", ("SUA_DOI",)),
    ]
    assert n.amendments[0].hanh_vi == ("sửa đổi", "bổ sung")


def test_parse_source_note_mixed_actions_with_several_docs_are_not_attributed():
    n = parse_source_note(
        "( Điều 15 Nghị định số 69/2010/NĐ-CP, có hiệu lực, được sửa đổi, có nội dung bị bãi bỏ "
        "bởi Điều 1 Nghị định số 118/2020/NĐ-CP có hiệu lực; Điều 2 Nghị định số 1/2021/NĐ-CP)"
    )
    assert n is not None
    assert [a.types for a in n.amendments] == [(), ()]
    # Một văn bản duy nhất trong vế: mọi hành vi đều quy cho nó.
    one = parse_source_note(
        "(Điều 1 Thông tư số 18/2018/TT-BGDĐT, có hiệu lực, có nội dung được sửa đổi, có nội "
        "dung bị bãi bỏ bởi Điều 1 Thông tư số 29/2021/TT-BGDĐT có hiệu lực)"
    )
    assert one is not None and one.amendments[0].types == ("SUA_DOI", "BAI_BO")


def test_parse_source_note_relation_in_main_title():
    n = parse_source_note(
        "(Điều 4 Thông tư số 13/2019/TT-BYT sửa đổi, bổ sung một số điều của Thông tư số "
        "39/2018/TT-BYT ngày 30 tháng 11 năm 2018 của Bộ trưởng Bộ Y tế, có hiệu lực)"
    )
    assert n is not None and n.amendments == ()
    assert [(ty, m.so_hieu) for ty, m in n.main_relations] == [("SUA_DOI", "39/2018/TT-BYT")]


def test_parse_source_note_without_number():
    assert parse_source_note("(Điều 99 Pháp lệnh Về Quyền ưu đãi, miễn trừ)") is None
    assert parse_source_note(None) is None


def test_parse_external_item():
    m = parse_external_item(
        "Điều 12. Nơi cư trú của công dân của Luật 81/2006/QH11 Cư trú ban hành ngày 29/11/2006"
    )
    assert m == DocMention("Luật", "81/2006/QH11", "81/2006/QH11", "12")
    assert parse_external_item("Điều 12. Nơi cư trú của công dân") is None


# --------------------------------------------------------------------------- quan hệ trong văn bản

HEAD = "Số: 20/2026/TT-BYT\nHà Nội, ngày 11 tháng 6 năm 2026\nTHÔNG TƯ\n"


def _rels(rels) -> list[tuple[str, str, str]]:
    return [(r.type, r.target.so_hieu, r.rule) for r in rels]


def test_header_relations():
    text = HEAD + (
        "SỬA ĐỔI, BỔ SUNG, BÃI BỎ MỘT SỐ ĐIỀU CỦA THÔNG TƯ SỐ 17/2014/TT-BYT NGÀY 02 THÁNG 6 NĂM "
        "2014 HƯỚNG DẪN NGHỊ ĐỊNH SỐ 06/2005/NĐ-CP\nCăn cứ Luật số 1/2020/QH14;"
    )
    # Chỉ văn bản đầu tiên sau động từ; Nghị định ở sau là phần mô tả của Thông tư 17.
    assert _rels(header_relations(text)) == [
        ("SUA_DOI", "17/2014/TT-BYT", "trich_yeu"),
        ("BAI_BO", "17/2014/TT-BYT", "trich_yeu"),
    ]
    not_verb_first = HEAD + "QUY ĐỊNH VỀ PHÍ THEO NGHỊ ĐỊNH SỐ 06/2005/NĐ-CP\nCăn cứ Luật;"
    assert header_relations(not_verb_first) == []
    no_cua = HEAD + "HƯỚNG DẪN THỰC HIỆN THEO QUY ĐỊNH TẠI NGHỊ ĐỊNH SỐ 06/2005/NĐ-CP\nCăn cứ Luật;"
    assert header_relations(no_cua) == []


def test_effect_relations():
    text = HEAD + (
        "QUY ĐỊNH VỀ ĐĂNG KIỂM\nCăn cứ Luật số 1/2020/QH14;\nĐiều 5. Hiệu lực\n"
        "1. Thông tư này có hiệu lực thi hành từ ngày 01 tháng 9 năm 2026 và thay thế Thông tư "
        "số 9/2010/TT-BYT ngày 1 tháng 1 năm 2010. "
        "2. Thông tư số 40/2016/TT-BGTVT quy định về đăng kiểm hết hiệu lực kể từ ngày Thông tư "
        "này có hiệu lực. "
        "3. Thông tư này bãi bỏ: a) Thông tư số 5/2015/TT-BYT; b) Điều 2 Thông tư số "
        "6/2015/TT-BYT ngày 2/2/2015. "
        "4. Thông tư số 7/2015/TT-BYT sửa đổi Thông tư số 8/2014/TT-BYT hết hiệu lực từ ngày ký."
    )
    assert sorted(_rels(effect_relations(text))) == [
        ("BAI_BO", "40/2016/TT-BGTVT", "het_hieu_luc"),
        ("BAI_BO", "5/2015/TT-BYT", "hieu_luc_bai_bo"),
        ("BAI_BO", "6/2015/TT-BYT", "hieu_luc_bai_bo"),
        ("THAY_THE", "9/2010/TT-BYT", "hieu_luc_thay_the"),
    ]  # khoản 4: văn bản gần "hết hiệu lực" nhất không đứng đầu vế, nên bỏ cả khoản


def test_effect_relations_until_other_rule_is_not_a_replacement():
    text = HEAD + (
        "VỀ VIỆC THỬ NGHIỆM\nCăn cứ Luật;\nQuyết định này có hiệu lực thi hành đến khi có quy "
        "định khác thay thế Nghị định số 45/2010/NĐ-CP ngày 21/4/2010."
    )
    assert effect_relations(text) == []


def test_extract_title_and_date():
    text = (
        "ỦY BAN NHÂN DÂN TỈNH HÀ NAM\nSố: 32/2010/QĐ-UBND\nPhủ Lý, ngày 30 tháng 9 năm 2010\n"
        "QUYẾT ĐỊNH\nBAN HÀNH QUY CHẾ LÀM VIỆC\nCỦA BAN CÔNG TÁC NGƯỜI CAO TUỔI TỈNH HÀ NAM\n"
        "UỶ BAN NHÂN DÂN TỈNH HÀ NAM\nCăn cứ Luật Người cao tuổi;"
    )
    assert extract_title(text) == (
        "BAN HÀNH QUY CHẾ LÀM VIỆC CỦA BAN CÔNG TÁC NGƯỜI CAO TUỔI TỈNH HÀ NAM"
    )
    assert extract_date(text) == "2010-09-30"
    assert extract_title("không có phần đầu") is None


def test_status_and_dates():
    assert clean_status("Hết hiệu lực: 01/07/2026") == "Hết hiệu lực: 01/07/2026"
    assert clean_status("Còn hiệu lực") == "Còn hiệu lực"
    assert clean_status("Đã biết Nội dung cấp ủy địa phương phối") is None
    assert iso_date("27/12/2017") == "2017-12-27"
    assert iso_date("23/01/2026 Ngày hợp nhất: 23/01/2026") == "2026-01-23"
    assert iso_date(None) is None


# --------------------------------------------------------------------------- phân giải số hiệu


def _meta(i: str, loai: str, key: str, issue_date: str | None = None) -> VbMeta:
    return VbMeta(i, 0, 0, loai, key, number_key(key), None, None, issue_date, None, None, 1000)


def test_resolve_by_type_copies_and_ambiguity():
    idx = VbIndex.build(
        [
            _meta("1", "Luật", "11/2020/QH14"),
            _meta("2", "Nghị quyết", "11/2020/QH14"),
            _meta("3", "Thông tư", "05/2021/TT-BTP", "01/02/2021"),
            _meta("4", "Thông tư", "05/2021/TT-BTP"),
            _meta("5", "Nghị định", "7/2019/NĐ-CP"),
            _meta("6", "Nghị định", "7/2019/NĐ-CP"),
            _meta("7", "Văn bản hợp nhất", "8/2019/NĐ-CP"),
            _meta("8", "Nghị định", "8/2019/NĐ-CP"),
        ]
    )
    hashes = {"3": "h", "4": "h", "5": "a", "6": "b"}

    def res(loai: str, so_hieu: str):
        return idx.resolve(DocMention(loai, so_hieu, number_key(so_hieu)), hashes)

    assert (res("Nghị quyết", "11/2020/QH14").status, res("Nghị quyết", "11/2020/QH14").doc_id) == (
        "theo_loai",
        "2",
    )
    assert res("Bộ luật", "11/2020/QH14").doc_id == "1"  # Luật và Bộ luật cùng nhóm
    copies = res("Thông tư", "5/2021/TT-BTP")
    assert (copies.status, copies.doc_id, copies.candidates) == ("ban_sao", "3", ("3", "4"))
    amb = res("Nghị định", "7/2019/NĐ-CP")
    assert (amb.status, amb.doc_id, amb.candidates) == ("mo_ho", None, ("5", "6"))
    assert res("Nghị định", "8/2019/NĐ-CP").doc_id == "8"  # bỏ văn bản hợp nhất
    assert res("Luật", "99/2099/QH99").status == "khong_tim_thay"


# --------------------------------------------------------------------------- build có vbpl


@pytest.fixture
def built_vbpl(fake_vbpl_hf: Path, tmp_path: Path):
    out = tmp_path / "legal.db"
    ok, report_path = build(
        fake_vbpl_hf,
        REVISION,
        out,
        tmp_path / "reports",
        Expect(chu_de=2, de_muc=3, dieu=12, ty_le_nguon_toi_thieu=0.5),
        today=TODAY,
        log=lambda *_: None,
        vbpl_revision=VBPL_REVISION,
    )
    assert ok
    con = sqlite3.connect(out)
    yield con, json.loads(report_path.read_text(encoding="utf-8"))
    con.close()


def _edges(con: sqlite3.Connection, *types: str) -> dict[tuple[str, str, str], dict]:
    q = f"SELECT src, dst, type, note FROM edges WHERE type IN ({','.join('?' * len(types))})"
    return {(s, d, t): json.loads(n) for s, d, t, n in con.execute(q, types)}


def test_documents_table(built_vbpl):
    con, report = built_vbpl
    rows = con.execute("SELECT id, so_hieu, loai, title, tinh_trang FROM documents ORDER BY id")
    docs = {r[0]: r[1:] for r in rows}
    assert set(docs) == {
        "vb:100",
        "vb:200",
        "vb:300",  # bản sao 301 trùng toàn văn bị gộp
        "vb:501",  # Nghị quyết, không phải Luật cùng số 500
        "vb:600",
        "vb:700",
        "vb:800",  # LIEN_QUAN tới Bộ luật Dân sự
        "vb:1000",
        "vb:1100",
    }
    assert docs["vb:100"] == ("10/2020/QH14", "Luật", "THỬ NGHIỆM PHÁP LUẬT", "Còn hiệu lực")
    assert report["so_van_ban"] == 9
    meta = dict(con.execute("SELECT key, value FROM meta").fetchall())
    assert meta["hf_revision_vbpl"] == VBPL_REVISION


def test_nguon_edges(built_vbpl):
    con, report = built_vbpl
    nguon = _edges(con, "NGUON")
    assert {(s, d) for s, d, _ in nguon} == {
        ("dieu:r01", "vb:100"),
        ("dieu:r02", "vb:100"),
        ("dieu:r02", "vb:200"),
        ("dieu:r03", "vb:300"),
        ("dieu:r04", "vb:501"),
        ("dieu:r07", "vb:600"),
        ("dieu:r08", "vb:100"),
        ("dieu:r08", "vb:200"),
        ("dieu:r08", "vb:700"),
    }
    assert nguon[("dieu:r02", "vb:100", "NGUON")] == {"vai_tro": "goc", "dieu": "2"}
    assert nguon[("dieu:r02", "vb:200", "NGUON")] == {
        "vai_tro": "tac_dong",
        "dieu": "1",
        "hanh_vi": ["sửa đổi"],
    }
    g = report["vbpl"]["ghi_chu_nguon"]
    assert (g["tong"], g["noi_duoc"], g["ty_le_noi_duoc"]) == (12, 6, 0.5)
    assert (g["goc_duy_nhat"], g["goc_theo_loai"], g["goc_ban_sao"]) == (4, 1, 1)
    assert (g["goc_khong_tim_thay"], g["goc_mo_ho"]) == (5, 1)


def test_document_relations(built_vbpl):
    con, report = built_vbpl
    rel = _edges(con, "SUA_DOI", "BAI_BO", "THAY_THE", "HUONG_DAN")
    assert {k: v["nguon"] for k, v in rel.items()} == {
        ("vb:200", "vb:100", "SUA_DOI"): "ghi_chu_nguon",
        ("vb:600", "vb:300", "SUA_DOI"): "trich_yeu_ghi_chu",  # vbpl trích yếu trùng, bỏ
        ("vb:1000", "vb:300", "BAI_BO"): "trich_yeu",
        ("vb:1100", "vb:100", "THAY_THE"): "hieu_luc_thay_the",
        ("vb:1100", "vb:501", "BAI_BO"): "het_hieu_luc",
    }
    # r08: hai văn bản trong một vế, hành vi lẫn loại → chỉ có NGUON, không có cạnh 700 → 100.
    assert not any(s == "vb:700" for s, _, _ in rel)
    q = report["vbpl"]["quan_he_vbpl"]
    # 1200 "đến khi có quy định khác thay thế": không phải thay thế. 1300 Kế hoạch: không phải
    # văn bản quy phạm. 1400 hướng dẫn Luật 10: HUONG_DAN chỉ nối khi cả hai đầu đã có.
    assert q["dich_ngoai_tap"] == 1
    assert (q["trich_yeu"], q["hieu_luc_thay_the"], q["het_hieu_luc"]) == (2, 1, 1)
    assert report["vbpl"]["van_ban_tac_dong"]["khong_ro_hanh_vi"] == 2


def test_lien_quan_to_document(built_vbpl):
    con, report = built_vbpl
    lq = _edges(con, "LIEN_QUAN")
    assert lq[("dieu:r01", "vb:800", "LIEN_QUAN")] == {"cach": "so_hieu", "dieu": "5"}
    assert report["vbpl"]["lien_quan_van_ban"] == {"theo_loai": 1}


def test_unresolved_report(built_vbpl):
    _, report = built_vbpl
    un = {(u["so_hieu"], u["ly_do"]): u for u in report["vbpl_khong_phan_giai"]}
    assert un[("1/2020/QH14", "khong_tim_thay")]["so_lan"] == 4
    assert un[("7/2019/NĐ-CP", "mo_ho")]["ung_vien"] == ["vb:400", "vb:401"]


def test_fts_van_ban(built_vbpl):
    con, _ = built_vbpl
    rows = con.execute(
        "SELECT d.id FROM fts_van_ban f JOIN documents d ON d.rowid = f.rowid "
        "WHERE fts_van_ban MATCH '\"hợp đồng thử nghiệm\"'"
    ).fetchall()
    assert rows == [("vb:100",)]


def test_min_ratio_check_fails(fake_vbpl_hf: Path, tmp_path: Path):
    ok, report_path = build(
        fake_vbpl_hf,
        REVISION,
        tmp_path / "legal.db",
        tmp_path / "reports",
        Expect(ty_le_nguon_toi_thieu=0.9),
        today=TODAY,
        log=lambda *_: None,
        vbpl_revision=VBPL_REVISION,
    )
    assert not ok
    report = json.loads(report_path.read_text(encoding="utf-8"))
    failed = [c for c in report["kiem_tra"] if not c["dat"]]
    assert failed == [
        {
            "ten": "ty_le_ghi_chu_nguon_noi_duoc",
            "mong_doi": 0.9,
            "thuc_te": 0.5,
            "so_sanh": ">=",
            "dat": False,
        }
    ]


def test_main_with_vbpl_and_no_vbpl(fake_vbpl_hf: Path, tmp_path: Path):
    cfg = tmp_path / "config.toml"
    cfg.write_text(
        f"""
[paths]
legal_db = "{tmp_path / "out" / "legal.db"}"

[build.vbpl]
min_ty_le_ghi_chu_nguon = 0.5

[datasets.phapdien]
repo_id = "tmquan/phapdien-moj-gov-vn"
revision = "{REVISION}"

[datasets.vbpl]
repo_id = "tmquan/thuvienphapluat-vn-vbpl"
revision = "{VBPL_REVISION}"
""",
        encoding="utf-8",
    )
    args = ["--config", str(cfg), "--hf-dir", str(fake_vbpl_hf)]
    assert build_db.main([*args, "--report-dir", str(tmp_path / "r1")]) == 0
    con = sqlite3.connect(tmp_path / "out" / "legal.db")
    assert con.execute("SELECT count(*) FROM documents").fetchone() == (9,)
    con.close()
    assert build_db.main([*args, "--report-dir", str(tmp_path / "r2"), "--no-vbpl"]) == 0
    con = sqlite3.connect(tmp_path / "out" / "legal.db")
    assert con.execute("SELECT count(*) FROM documents").fetchone() == (0,)
    con.close()
