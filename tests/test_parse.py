"""crawl/parse.py: tách trang vbpl.vn đã lưu thành metadata và đơn vị, chạy trên fixture."""

from __future__ import annotations

import gzip
import json
from collections import Counter
from pathlib import Path

import pytest

from crawl import parse
from tests.vbpl_mau import DOC, NOI_DUNG, TRANG_MAU, html, trang


def test_doc_file_doc_ca_gz_lan_text(tmp_path: Path) -> None:
    (tmp_path / "a.xml.gz").write_bytes(gzip.compress("Điều".encode()))
    (tmp_path / "b.xml").write_text("Điều", encoding="utf-8")
    assert parse.doc_file(tmp_path / "a.xml.gz") == parse.doc_file(tmp_path / "b.xml") == "Điều"


def test_tach_trang_nghi_dinh_112_2017() -> None:
    doc, dv, noi_dung = parse.tach_trang(parse.doc_file(TRANG_MAU))
    assert doc["id"] == "127367"
    assert doc["docNum"] == "112/2017/NĐ-CP"
    assert doc["effStatus"]["code"] == "HHL1P"
    assert Counter(d.cap for d in dv) == {
        "mo_dau": 1,
        "chuong": 5,
        "dieu": 16,
        "khoan": 46,
        "diem": 52,
        "phu_luc": 2,
    }
    nhan = [d.nhan for d in dv]
    assert nhan[:4] == ["Phần mở đầu", "Chương I", "Điều 1", "Điều 1 khoản 1"]
    assert "Điều 2 khoản 1 điểm a" in nhan
    assert nhan[-2:] == ["Phần cuối", "PHỤ LỤC TỔNG HỢP CÁC MẪU BIỂU"]
    assert "Căn cứ Luật tổ chức Chính phủ" in dv[0].text
    assert "Nguyễn Xuân Phúc" in dv[-2].text
    assert "BẢN KHAI CÁ NHÂN" in dv[-1].text
    assert len({d.uuid for d in dv}) == len(dv)
    assert [d.thu_tu for d in dv] == list(range(len(dv)))
    assert noi_dung.startswith("<")


def test_cha_theo_cap_bac() -> None:
    _, dv, _ = parse.tach_trang(parse.doc_file(TRANG_MAU))
    theo_uuid = {d.uuid: d for d in dv}

    def cha(nhan: str) -> str | None:
        d = next(d for d in dv if d.nhan == nhan)
        return theo_uuid[d.cha].nhan if d.cha else None

    assert cha("Chương I") is None
    assert cha("Điều 1") == "Chương I"
    assert cha("Điều 4") == "Chương II"
    assert cha("Điều 2 khoản 1") == "Điều 2"
    assert cha("Điều 2 khoản 1 điểm a") == "Điều 2 khoản 1"
    assert cha("Phần mở đầu") is None
    assert all(d.cha is None or d.cha in theo_uuid for d in dv)


def test_cha_khi_khong_co_chuong_va_noi_dung_la_con() -> None:
    dv = parse.tach_don_vi(
        html(
            ("article", "d1", "Điều 1. A"),
            ("clause", "k1", "1. B"),
            ("content", "n1", "Đoạn nội dung"),
            ("article", "d2", "Điều 2. C"),
            ("item", "a2", "a) Điểm ngay dưới điều"),
        )
    )
    assert [(d.nhan, d.cha) for d in dv] == [
        ("Điều 1", None),
        ("Điều 1 khoản 1", "d1"),
        ("Điều 1 khoản 1 (nội dung)", "k1"),
        ("Điều 2", None),
        ("Điều 2 điểm a", "d2"),
    ]


def test_tach_trang_do_dai_khoi_t_theo_byte() -> None:
    # Toàn văn tiếng Việt có ký tự nhiều byte: cắt theo số ký tự sẽ lấn sang phần sau khối T.
    _, dv, noi_dung = parse.tach_trang(trang(DOC, NOI_DUNG))
    assert noi_dung == NOI_DUNG
    assert [d.nhan for d in dv] == [
        "Chương I",
        "Điều 1",
        "Điều 1 khoản 1",
        "Điều 1 khoản 1 điểm a",
        "Điều 1 khoản 2",
    ]


def test_tach_don_vi_gop_doan_khong_id_va_trung_id() -> None:
    dv = parse.tach_don_vi(
        '<p class="prov-chapter" id="c1">Chương I</p>'
        '<p class="prov-chapter" id="c1">NHỮNG QUY ĐỊNH CHUNG</p>'
        '<p class="prov-article" id="d1">Điều 1. Phạm vi</p>'
        '<p class="prov-content">Đoạn tiếp theo không có id.</p>'
    )
    assert [(d.cap, d.text) for d in dv] == [
        ("chuong", "Chương I NHỮNG QUY ĐỊNH CHUNG"),
        ("dieu", "Điều 1. Phạm vi Đoạn tiếp theo không có id."),
    ]


def test_bang_giua_dieu_va_phu_luc_cuoi() -> None:
    bang = "<table><tr><td>Mức</td><td>500.000 đồng</td></tr></table><p>&nbsp;</p>"
    cuoi = (
        "<p>Nơi nhận: - Như trên</p>"
        "<p><strong>PHỤ LỤC I</strong></p><p>(Kèm theo Nghị định)</p><table><tr><td>Mẫu 1</td>"
        "</tr></table><p><strong>Phụ lục II</strong></p><p>DANH MỤC</p><p>Mẫu 2</p>"
    )
    dv = parse.tach_don_vi(
        "<p>CHÍNH PHỦ</p><p><em>Căn cứ Luật X;</em></p>"
        + html(("article", "d1", "Điều 1. A"), ("clause", "k1", "1. B"))
        + bang
        + html(("clause", "k2", "2. C"))
        + cuoi
    )
    assert [(d.uuid, d.cap, d.nhan, d.cha) for d in dv] == [
        ("mo_dau-0", "mo_dau", "Phần mở đầu", None),
        ("d1", "dieu", "Điều 1", None),
        ("k1", "khoan", "Điều 1 khoản 1", "d1"),
        ("phu_luc-1", "phu_luc", "Điều 1 khoản 1 (bảng)", "k1"),
        ("k2", "khoan", "Điều 1 khoản 2", "d1"),
        ("phu_luc-2", "phu_luc", "Phần cuối", None),
        ("phu_luc-3", "phu_luc", "PHỤ LỤC I", None),
        ("phu_luc-4", "phu_luc", "Phụ lục II DANH MỤC", None),
    ]
    assert dv[3].text == "Mức 500.000 đồng"
    assert dv[6].text == "PHỤ LỤC I (Kèm theo Nghị định) Mẫu 1"


def test_khong_co_prov_thi_toan_bo_la_mo_dau() -> None:
    dv = parse.tach_don_vi("<p>Văn bản chưa tách điều</p><table><tr><td>x</td></tr></table>")
    assert [(d.cap, d.text) for d in dv] == [("mo_dau", "Văn bản chưa tách điều x")]
    assert parse.tach_don_vi("") == []


def test_tach_trang_khong_co_initial_doc() -> None:
    with pytest.raises(ValueError, match="initialDoc"):
        parse.tach_trang("<html><body>Trang lỗi</body></html>")


def test_ghi_parsed(tmp_path: Path) -> None:
    doc, dv, _ = parse.tach_trang(trang({**DOC, "updatedDate": "2026-12-07"}, NOI_DUNG))
    p = parse.ghi_parsed(
        tmp_path / "parsed", "9001", "https://vbpl.vn/van-ban/chi-tiet/x--9001", doc, dv
    )
    out = json.loads(p.read_text(encoding="utf-8"))
    assert out["id"] == "9001"
    assert out["nguon"] == "vbpl_gov"
    assert out["url"].endswith("--9001")
    assert out["meta"]["docNum"] == "1/2026/NĐ-CP"
    assert "viewCount" not in out["meta"] and "updatedDate" not in out["meta"]
    assert out["don_vi"][2] == {
        "uuid": "k1",
        "thu_tu": 2,
        "cap": "khoan",
        "nhan": "Điều 1 khoản 1",
        "text": "1. Khoản một.",
        "cha": "d1",
    }
    assert list((tmp_path / "parsed").iterdir()) == [p]  # không còn file tạm
