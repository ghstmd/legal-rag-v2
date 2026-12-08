"""crawl/doi_chieu_vbpl.py: trạng thái và đối chiếu, chạy offline trên tests/fixtures/vbpl."""

from __future__ import annotations

import gzip
import json
import sqlite3
from pathlib import Path

import pytest

from crawl import doi_chieu_vbpl as dc
from crawl.parse import tach_trang
from tests.vbpl_mau import DOC, NOI_DUNG, TRANG_MAU, VBPL, html, trang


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
    _them_url(con, "z_item_id", "luat", da_co=1)
    con.execute("UPDATE url SET khop_theo='item_id' WHERE id='z_item_id'")
    _them_url(con, "e_khong_doi", "luat", lastmod="2026-05-08", tai_luc_lastmod="2026-05-08")
    _them_url(con, "f_bien_mat", "luat", bien_mat=1)
    kh = dc.ke_hoach(con, None)
    assert [u for u, _ in kh] == ["u/z_item_id", "u/d_da_co", "u/c_hop_nhat", "u/b_doi", "u/a_moi"]
    assert [ly for _, ly in kh] == [dc.LY_DO[i] for i in (0, 0, 1, 2, 3)]
    assert len(dc.ke_hoach(con, 2)) == 2
    assert dc.ke_hoach(con, 0) == []


def test_so_hieu_legal(tmp_path: Path) -> None:
    lg = sqlite3.connect(tmp_path / "legal.db")
    lg.execute("CREATE TABLE documents (so_hieu TEXT)")
    lg.executemany("INSERT INTO documents VALUES(?)", [("112/2017/NĐ-CP",), (None,)])
    lg.commit()
    lg.close()
    assert dc.so_hieu_legal(tmp_path / "legal.db") == {"112-2017-nd-cp"}


def test_danh_dau_da_co_ba_cach_khop(con: sqlite3.Connection) -> None:
    so_hieu = {"112-2017-nd-cp", "09-2026", "5-2020-qh14"}
    con.executemany(
        "INSERT INTO url(id, url, so_hieu_slug) VALUES(?,?,?)",
        [
            ("18562", "u1", None),  # ItemID pháp điển trỏ tới, slug không có số hiệu
            ("2", "u2", "112-2017-nd-cp-quy-dinh-ve-che"),  # khớp slug
            ("3", "u3", "09-2026-tt-btc-huong-dan"),  # chỉ khớp 2 token: không tính
            ("4", "u4", "5-2020-qh14-luat-x"),  # slug khớp nhưng docNum đã tải thì khác: không tính
            ("5", "u5", "1-2000-nd-cp-x"),  # slug sai, docNum đã tải khớp
        ],
    )
    con.executemany(
        "INSERT INTO trang(id, so_hieu) VALUES(?,?)", [("4", "5/2021/QH15"), ("5", "05/2020/QH14")]
    )
    con.execute("UPDATE trang SET so_hieu='5/2020/QH14' WHERE id='5'")
    kq = dc.danh_dau_da_co(con, so_hieu, item_ids={"18562", "99999"})
    assert kq == {"url": 5, "khop": 3, "item_id": 1, "slug": 1, "doc_num": 1}
    assert dict(con.execute("SELECT id, khop_theo FROM url WHERE da_co_trong_legal=1")) == {
        "18562": "item_id",
        "2": "slug",
        "5": "doc_num",
    }
    # Chạy lại với tập khác thì xóa dấu cũ.
    dc.danh_dau_da_co(con, set())
    assert con.execute("SELECT count(*) FROM url WHERE da_co_trong_legal=1").fetchone() == (0,)


def test_mo_nang_cap_file_trang_thai_cu(tmp_path: Path) -> None:
    cu = sqlite3.connect(tmp_path / "s.db")
    cu.executescript(
        "CREATE TABLE url (id TEXT PRIMARY KEY, url TEXT NOT NULL, loai TEXT, so_hieu_slug TEXT,"
        " lastmod TEXT, lastmod_truoc TEXT, lan_dau_thay TEXT, lan_cuoi_thay TEXT,"
        " bien_mat INTEGER DEFAULT 0, da_co_trong_legal INTEGER DEFAULT 0);"
        "CREATE TABLE phien (bat_dau TEXT, ket_thuc TEXT, so_request INTEGER, so_trang INTEGER,"
        " so_trang_doi INTEGER, so_byte INTEGER, ly_do_dung TEXT);"
    )
    cu.close()
    con = dc.mo(tmp_path / "s.db")
    assert "khop_theo" in {r[1] for r in con.execute("PRAGMA table_info(url)")}
    assert "ma_dung" in {r[1] for r in con.execute("PRAGMA table_info(phien)")}
    con.close()


# ---------- tầng 2: nội dung ----------


def test_meta_hash_bo_truong_do_lich_dinh_ky_doi() -> None:
    goc = dc.meta_hash(DOC)
    lich = {**DOC, "viewCount": 999, "updatedDate": "2026-12-07", "updatedBy": "System Scheduler"}
    assert dc.meta_hash(lich) == goc
    assert dc.meta_hash({**DOC, "effStatus": {"code": "HHL"}}) != goc


def test_nap_trang_lan_dau_roi_khong_doi(con: sqlite3.Connection) -> None:
    kq = dc.nap_trang(con, "127367", TRANG_MAU)
    assert kq["loai"] == "lan_dau"
    assert kq["so_hieu"] == "112/2017/NĐ-CP"
    assert kq["so_don_vi"] == 122
    assert dc.nap_trang(con, "127367", TRANG_MAU)["loai"] == "khong_doi"
    assert con.execute("SELECT count(*) FROM don_vi WHERE id_vb='127367'").fetchone() == (122,)
    assert [r[0] for r in con.execute("SELECT loai FROM thay_doi")] == ["lan_dau"]


def test_nap_trang_id_khac_url(con: sqlite3.Connection) -> None:
    with pytest.raises(ValueError, match="khác id"):
        dc.nap_trang(con, "999", TRANG_MAU)


def test_nap_trang_chi_doi_truong_dinh_ky_la_khong_doi(
    con: sqlite3.Connection, tmp_path: Path
) -> None:
    dc.nap_trang(con, "9001", _ghi(tmp_path, "a.html", trang(DOC, NOI_DUNG)))
    lich = {**DOC, "viewCount": 50, "updatedDate": "2026-12-08"}
    kq = dc.nap_trang(con, "9001", _ghi(tmp_path, "b.html", trang(lich, NOI_DUNG)))
    assert kq["loai"] == "khong_doi"


def test_nap_trang_co_doi_them_bot_sua(con: sqlite3.Connection, tmp_path: Path) -> None:
    dc.nap_trang(con, "9001", _ghi(tmp_path, "a.html", trang(DOC, NOI_DUNG)))
    moi = html(
        ("chapter", "c1", "Chương I"),
        ("article", "d1", "Điều 1. Phạm vi điều chỉnh"),
        ("clause", "k1", "1. Khoản một đã sửa."),
        ("item", "a1", "a) Điểm a."),
        ("clause", "k3", "2. Khoản hai thay mới."),
        ("clause", "k4", "3. Khoản ba."),
    )
    doc = {**DOC, "effStatus": {"code": "HHL1P"}}
    kq = dc.nap_trang(con, "9001", _ghi(tmp_path, "b.html", trang(doc, moi)))
    assert kq["loai"] == "co_doi"
    assert kq["eff_status"] == "CHL -> HHL1P"
    assert kq["sua"] == ["Điều 1 khoản 1"]
    assert kq["them"] == ["Điều 1 khoản 2", "Điều 1 khoản 3"]
    assert kq["bot"] == ["Điều 1 khoản 2"]
    nhat_ky = [json.loads(r[0]) for r in con.execute("SELECT chi_tiet FROM thay_doi")]
    assert nhat_ky[-1]["sua"] == ["Điều 1 khoản 1"]


def test_nap_trang_uuid_cap_lai_thi_so_theo_nhan(con: sqlite3.Connection, tmp_path: Path) -> None:
    dc.nap_trang(con, "9001", _ghi(tmp_path, "a.html", trang(DOC, NOI_DUNG)))
    cap_lai = NOI_DUNG.replace('id="', 'id="moi-').replace("Khoản hai.", "Khoản hai sửa.") + html(
        ("clause", "moi-k3", "3. Khoản ba.")
    )
    kq = dc.nap_trang(con, "9001", _ghi(tmp_path, "b.html", trang(DOC, cap_lai)))
    assert kq["loai"] == "co_doi"
    assert kq["so_theo"] == "nhan"
    assert kq["uuid_chung"] == 0
    assert (kq["them"], kq["bot"], kq["sua"]) == (["Điều 1 khoản 3"], [], ["Điều 1 khoản 2"])


def test_thong_ke(con: sqlite3.Connection, tmp_path: Path) -> None:
    dc.nap_sitemap(con, [str(VBPL / "sitemap_mau.xml")])
    dc.nap_trang(con, "127367", TRANG_MAU)
    doc, dv, nd = tach_trang(trang(DOC, NOI_DUNG))
    dc.nap_trang_da_tach(con, "9001", doc, dv, nd)
    doc["effStatus"] = {"code": "HHL"}
    dc.nap_trang_da_tach(con, "9001", doc, dv, nd)
    con.execute("INSERT INTO phien VALUES('2026-12-07T15:00:00+00:00','x',3,1,1,10,'xong','xong')")
    tk = dc.thong_ke(con)
    assert (tk["url_dang_co"], tk["da_tai"]) == (50, 2)
    assert tk["can_tai"] == {"văn bản mới": 49}
    assert tk["eff_status"] == {"HHL1P": 1, "HHL": 1}
    assert tk["doi_gan_day"][0]["eff_status"] == "CHL -> HHL"
    assert tk["phien"][0]["ma_dung"] == "xong"
