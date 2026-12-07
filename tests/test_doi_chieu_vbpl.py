"""crawl/doi_chieu_vbpl.py: đối chiếu sitemap và nội dung, chạy offline trên tests/fixtures/vbpl."""

from __future__ import annotations

import gzip
import json
import sqlite3
from collections import Counter
from pathlib import Path

import pytest

from crawl import doi_chieu_vbpl as dc

VBPL = Path(__file__).parent / "fixtures" / "vbpl"
TRANG_MAU = VBPL / "127367.html.gz"


def _trang(doc: dict, noi_dung: str) -> str:
    """Trang giả cùng cấu trúc RSC với vbpl.vn: initialDoc trỏ tới khối T chứa toàn văn."""
    doc = {**doc, "documentContent": {"content": "$2b"}}
    n = len(noi_dung.encode("utf-8"))
    payload = [
        '0:{"x":1,"initialDoc":' + json.dumps(doc, ensure_ascii=False) + "}\n",
        f"2b:T{n:x},{noi_dung}",
        '3:["phần sau khối T"]\n',
    ]
    return "".join(
        f"<script>self.__next_f.push([1,{json.dumps(p, ensure_ascii=False)}])</script>"
        for p in payload
    )


def _html(*doan: tuple[str, str, str]) -> str:
    return "".join(f'<p class="prov-{c}" id="{u}">{t}</p>' for c, u, t in doan)


DOC = {"id": "9001", "docNum": "1/2026/NĐ-CP", "effStatus": {"code": "CHL"}, "viewCount": 1}
NOI_DUNG = _html(
    ("chapter", "c1", "Chương I"),
    ("article", "d1", "Điều 1. Phạm vi điều chỉnh"),
    ("clause", "k1", "1. Khoản một."),
    ("item", "a1", "a) Điểm a."),
    ("clause", "k2", "2. Khoản hai."),
)


@pytest.fixture
def con(tmp_path: Path) -> sqlite3.Connection:
    c = dc.mo(tmp_path / "state.db")
    yield c
    c.close()


def _ghi(tmp_path: Path, ten: str, noi_dung: str) -> Path:
    p = tmp_path / ten
    p.write_text(noi_dung, encoding="utf-8")
    return p


# ---------- tiện ích ----------


def test_doc_file_doc_ca_gz_lan_text(tmp_path: Path) -> None:
    (tmp_path / "a.xml.gz").write_bytes(gzip.compress("Điều".encode()))
    (tmp_path / "b.xml").write_text("Điều", encoding="utf-8")
    assert dc.doc_file(tmp_path / "a.xml.gz") == dc.doc_file(tmp_path / "b.xml") == "Điều"


def test_tach_url_id_so_uuid_hau_to() -> None:
    goc = "https://vbpl.vn/van-ban/chi-tiet/"
    assert dc.tach_url(goc + "nghi-dinh-so-112-2017-nd-cp-quy-dinh-ve-che-do-x--127367") == (
        "127367",
        "nghi-dinh",
        "112-2017-nd-cp-quy-dinh-ve-che",
    )
    uuid = "019184a0-bd60-11f1-9a2b-ff1042580c05"
    vb_id, loai, _ = dc.tach_url(goc + f"van-ban-hop-nhat-so-5-vbhn-bnv-x--{uuid}")
    assert (vb_id, loai) == (uuid, "van-ban-hop-nhat")
    assert dc.tach_url(goc + "quyet-dinh-ve-viec-x--hhtquyetdinh_123")[:2] == (
        "hhtquyetdinh_123",
        "quyet-dinh",
    )
    assert dc.tach_url(goc + "cong-van-khong-so--42")[2] is None


# ---------- tầng 1: sitemap ----------


def _sitemap(*url: tuple[str, str]) -> str:
    dong = "".join(
        f"<url><loc>https://vbpl.vn/van-ban/chi-tiet/{s}</loc><lastmod>{m}</lastmod></url>"
        for s, m in url
    )
    return f'<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">{dong}</urlset>'


def test_nap_sitemap_mau_50_url(con: sqlite3.Connection) -> None:
    kq = dc.nap_sitemap(con, [str(VBPL / "sitemap_mau.xml")])
    assert kq == {"url": 50, "moi": 50, "doi": 0, "giu": 0, "bien_mat": 0}
    ids = [r[0] for r in con.execute("SELECT id FROM url")]
    assert "127367" in ids
    assert any(len(i) == 36 for i in ids)  # UUID
    assert any("_" in i for i in ids)  # id có hậu tố


def test_nap_sitemap_moi_doi_giu_bien_mat(con: sqlite3.Connection, tmp_path: Path) -> None:
    lan1 = _ghi(
        tmp_path,
        "1.xml",
        _sitemap(
            ("a-so-1-2020-nd-cp--1", "2026-05-08"), ("b--2", "2026-05-08"), ("c--3", "2026-05-08")
        ),
    )
    dc.nap_sitemap(con, [str(lan1)], day_du=True)
    lan2 = _sitemap(
        ("a-so-1-2020-nd-cp--1", "2026-11-30"), ("b--2", "2026-05-08"), ("d--4", "2026-12-01")
    )
    p = tmp_path / "2.xml.gz"
    p.write_bytes(gzip.compress(lan2.encode()))

    # Nạp một phần: URL "3" vắng mặt có thể nằm ở file khác, nên không đánh dấu biến mất.
    kq = dc.nap_sitemap(con, [str(p)], day_du=False)
    assert kq == {"url": 3, "moi": 1, "doi": 1, "giu": 1, "bien_mat": 0}
    assert con.execute("SELECT bien_mat FROM url WHERE id='3'").fetchone() == (0,)
    assert con.execute("SELECT lastmod, lastmod_truoc FROM url WHERE id='1'").fetchone() == (
        "2026-11-30",
        "2026-05-08",
    )

    kq = dc.nap_sitemap(con, [str(p)], day_du=True)
    assert kq["bien_mat"] == 1
    assert con.execute("SELECT bien_mat FROM url WHERE id='3'").fetchone() == (1,)
    assert con.execute("SELECT loai FROM thay_doi WHERE id_vb='3'").fetchone() == (
        "bien_mat_khoi_sitemap",
    )


def _them_url(con: sqlite3.Connection, vb_id: str, loai: str, **kw: object) -> None:
    con.execute(
        "INSERT INTO url(id, url, loai, lastmod, bien_mat, da_co_trong_legal) VALUES(?,?,?,?,?,?)",
        (
            vb_id,
            f"u/{vb_id}",
            loai,
            kw.get("lastmod", "2026-11-01"),
            kw.get("bien_mat", 0),
            kw.get("da_co", 0),
        ),
    )
    if "tai_luc_lastmod" in kw:
        con.execute(
            "INSERT INTO trang(id, lastmod_khi_tai) VALUES(?,?)", (vb_id, kw["tai_luc_lastmod"])
        )


def test_ke_hoach_thu_tu_uu_tien(con: sqlite3.Connection) -> None:
    _them_url(con, "a_moi", "nghi-dinh")
    _them_url(con, "b_doi", "thong-tu", lastmod="2026-11-30", tai_luc_lastmod="2026-05-08")
    _them_url(con, "c_hop_nhat", "van-ban-hop-nhat")
    _them_url(con, "d_da_co", "luat", da_co=1)
    _them_url(con, "e_khong_doi", "luat", lastmod="2026-05-08", tai_luc_lastmod="2026-05-08")
    _them_url(con, "f_bien_mat", "luat", bien_mat=1)
    kh = dc.ke_hoach(con, None)
    assert [u for u, _ in kh] == ["u/d_da_co", "u/c_hop_nhat", "u/b_doi", "u/a_moi"]
    assert [ly for _, ly in kh] == [dc.LY_DO[i] for i in range(4)]
    assert len(dc.ke_hoach(con, 2)) == 2


def test_danh_dau_da_co_toi_thieu_3_token(con: sqlite3.Connection, tmp_path: Path) -> None:
    lg = sqlite3.connect(tmp_path / "legal.db")
    lg.execute("CREATE TABLE documents (so_hieu TEXT)")
    lg.executemany("INSERT INTO documents VALUES(?)", [("112/2017/NĐ-CP",), ("09-2026",)])
    lg.commit()
    lg.close()
    con.executemany(
        "INSERT INTO url(id, url, so_hieu_slug) VALUES(?,?,?)",
        [
            ("1", "u1", "112-2017-nd-cp-quy-dinh-ve-che"),
            ("2", "u2", "09-2026-tt-btc-huong-dan"),  # chỉ khớp 2 token: không tính
            ("3", "u3", "5-2020-qh14-luat-x"),
        ],
    )
    kq = dc.danh_dau_da_co(con, str(tmp_path / "legal.db"), "documents", "so_hieu")
    assert kq["khop"] == 1
    assert [r[0] for r in con.execute("SELECT id FROM url WHERE da_co_trong_legal=1")] == ["1"]


# ---------- tầng 2: nội dung ----------


def test_tach_trang_nghi_dinh_112_2017() -> None:
    doc, dv, noi_dung = dc.tach_trang(dc.doc_file(TRANG_MAU))
    assert doc["id"] == "127367"
    assert doc["docNum"] == "112/2017/NĐ-CP"
    assert doc["effStatus"]["code"] == "HHL1P"
    assert Counter(d.cap for d in dv) == {"chuong": 5, "dieu": 16, "khoan": 46, "diem": 52}
    nhan = [d.nhan for d in dv]
    assert nhan[:3] == ["Chương I", "Điều 1", "Điều 1 khoản 1"]
    assert "Điều 2 khoản 1 điểm a" in nhan
    assert len({d.uuid for d in dv}) == len(dv)
    assert [d.thu_tu for d in dv] == list(range(len(dv)))
    assert noi_dung.startswith("<")


def test_tach_trang_do_dai_khoi_t_theo_byte() -> None:
    # Toàn văn tiếng Việt có ký tự nhiều byte: cắt theo số ký tự sẽ lấn sang phần sau khối T.
    _, dv, noi_dung = dc.tach_trang(_trang(DOC, NOI_DUNG))
    assert noi_dung == NOI_DUNG
    assert [d.nhan for d in dv] == [
        "Chương I",
        "Điều 1",
        "Điều 1 khoản 1",
        "Điều 1 khoản 1 điểm a",
        "Điều 1 khoản 2",
    ]


def test_tach_don_vi_gop_doan_khong_id_va_trung_id() -> None:
    dv = dc.tach_don_vi(
        '<p class="prov-chapter" id="c1">Chương I</p>'
        '<p class="prov-chapter" id="c1">NHỮNG QUY ĐỊNH CHUNG</p>'
        '<p class="prov-article" id="d1">Điều 1. Phạm vi</p>'
        '<p class="prov-content">Đoạn tiếp theo không có id.</p>'
    )
    assert [(d.cap, d.text) for d in dv] == [
        ("chuong", "Chương I NHỮNG QUY ĐỊNH CHUNG"),
        ("dieu", "Điều 1. Phạm vi Đoạn tiếp theo không có id."),
    ]


def test_tach_trang_khong_co_initial_doc() -> None:
    with pytest.raises(ValueError, match="initialDoc"):
        dc.tach_trang("<html><body>Trang lỗi</body></html>")


def test_meta_hash_bo_truong_do_lich_dinh_ky_doi() -> None:
    goc = dc.meta_hash(DOC)
    lich = {**DOC, "viewCount": 999, "updatedDate": "2026-12-07", "updatedBy": "System Scheduler"}
    assert dc.meta_hash(lich) == goc
    assert dc.meta_hash({**DOC, "effStatus": {"code": "HHL"}}) != goc


def test_nap_trang_lan_dau_roi_khong_doi(con: sqlite3.Connection) -> None:
    kq = dc.nap_trang(con, "127367", TRANG_MAU)
    assert kq["loai"] == "lan_dau"
    assert kq["so_hieu"] == "112/2017/NĐ-CP"
    assert kq["so_don_vi"] == 119
    assert dc.nap_trang(con, "127367", TRANG_MAU)["loai"] == "khong_doi"
    assert con.execute("SELECT count(*) FROM don_vi WHERE id_vb='127367'").fetchone() == (119,)
    assert [r[0] for r in con.execute("SELECT loai FROM thay_doi")] == ["lan_dau"]


def test_nap_trang_id_khac_url(con: sqlite3.Connection) -> None:
    with pytest.raises(ValueError, match="khác id"):
        dc.nap_trang(con, "999", TRANG_MAU)


def test_nap_trang_chi_doi_truong_dinh_ky_la_khong_doi(
    con: sqlite3.Connection, tmp_path: Path
) -> None:
    dc.nap_trang(con, "9001", _ghi(tmp_path, "a.html", _trang(DOC, NOI_DUNG)))
    lich = {**DOC, "viewCount": 50, "updatedDate": "2026-12-08"}
    kq = dc.nap_trang(con, "9001", _ghi(tmp_path, "b.html", _trang(lich, NOI_DUNG)))
    assert kq["loai"] == "khong_doi"


def test_nap_trang_co_doi_them_bot_sua(con: sqlite3.Connection, tmp_path: Path) -> None:
    dc.nap_trang(con, "9001", _ghi(tmp_path, "a.html", _trang(DOC, NOI_DUNG)))
    moi = _html(
        ("chapter", "c1", "Chương I"),
        ("article", "d1", "Điều 1. Phạm vi điều chỉnh"),
        ("clause", "k1", "1. Khoản một đã sửa."),
        ("item", "a1", "a) Điểm a."),
        ("clause", "k3", "2. Khoản hai thay mới."),
        ("clause", "k4", "3. Khoản ba."),
    )
    doc = {**DOC, "effStatus": {"code": "HHL1P"}}
    kq = dc.nap_trang(con, "9001", _ghi(tmp_path, "b.html", _trang(doc, moi)))
    assert kq["loai"] == "co_doi"
    assert kq["eff_status"] == "CHL -> HHL1P"
    assert kq["sua"] == ["Điều 1 khoản 1"]
    assert kq["them"] == ["Điều 1 khoản 2", "Điều 1 khoản 3"]
    assert kq["bot"] == ["Điều 1 khoản 2"]
    nhat_ky = [json.loads(r[0]) for r in con.execute("SELECT chi_tiet FROM thay_doi")]
    assert nhat_ky[-1]["sua"] == ["Điều 1 khoản 1"]


def test_nap_trang_uuid_doi_gan_het_thi_canh_bao(con: sqlite3.Connection, tmp_path: Path) -> None:
    dc.nap_trang(con, "9001", _ghi(tmp_path, "a.html", _trang(DOC, NOI_DUNG)))
    cap_lai = NOI_DUNG.replace('id="', 'id="moi-').replace("Khoản hai.", "Khoản hai sửa.")
    kq = dc.nap_trang(con, "9001", _ghi(tmp_path, "b.html", _trang(DOC, cap_lai)))
    assert kq["loai"] == "co_doi"
    assert "canh_bao" in kq
    assert "them" not in kq
