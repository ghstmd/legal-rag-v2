"""crawl/ghep_noi.py: ItemID trong ghi chú nguồn pháp điển, đo tỷ lệ ghép với sitemap."""

from __future__ import annotations

from pathlib import Path

import pyarrow as pa
import pyarrow.parquet as pq

from crawl import doi_chieu_vbpl as dc
from crawl import ghep_noi

KIEU = pa.list_(pa.struct([("text", pa.string()), ("href", pa.string())]))
GOC = "http://vbpl.vn/TW/Pages/vbpq-toanvan.aspx?ItemID="


def ghi_phap_dien(thu_muc: Path) -> Path:
    thu_muc.mkdir(parents=True)
    links = [
        [{"text": "(Điều 1 Luật số 32/2004/QH11 An ninh Quốc gia)", "href": GOC + "18562#Dieu_1"}],
        [{"text": "(Điều 2 Luật số 32/2004/QH11)", "href": GOC + "18562#Dieu_2"}],
        [
            {"text": "(Điều 3 Nghị định 112/2017/NĐ-CP)", "href": GOC + "127367"},
            {"text": "(Khoản 2 Điều 1 Thông tư 01/VBHN-BTP)", "href": GOC + "555"},
        ],
        [{"text": "(Điều 5 Quyết định số 44/2008/QĐ-BCT)", "href": GOC + "12722"}],
        [{"text": "(Điều 6 văn bản không ghi số hiệu)", "href": GOC + "777"}],
        [{"text": "(Điều 7 trỏ tới trang khác)", "href": "https://phapdien.moj.gov.vn/x"}],
        None,
    ]
    pq.write_table(pa.table({"source_links": pa.array(links, type=KIEU)}), thu_muc / "d-0.parquet")
    return thu_muc


def test_doc_item_id(tmp_path: Path) -> None:
    ids = ghep_noi.doc_item_id(ghi_phap_dien(tmp_path / "documents"))
    assert ids == {
        "18562": "32-2004-qh11",
        "127367": "112-2017-nd-cp",
        "555": "01-vbhn-btp",
        "12722": "44-2008-qd-bct",
        "777": None,
    }


def test_bao_cao_va_bang_markdown(tmp_path: Path) -> None:
    ids = ghep_noi.doc_item_id(ghi_phap_dien(tmp_path / "documents"))
    con = dc.mo(tmp_path / "s.db")
    goc = "https://vbpl.vn/van-ban/chi-tiet/"
    con.executemany(
        "INSERT INTO url(id, url) VALUES(?,?)",
        [
            ("18562", goc + "luat-so-32-2004-qh11-an-ninh-quoc-gia--18562"),
            ("127367", goc + "nghi-dinh-so-112-2017-nd-cp-quy-dinh--127367"),
            ("12722", goc + "quyet-dinh-so-44-2008-qd-btm-ban-hanh--12722"),  # ghi chú gõ sai
            ("777", goc + "van-ban--777"),
            ("abc-uuid", goc + "van-ban-hop-nhat--abc-uuid"),
        ],
    )
    con.execute("INSERT INTO trang(id, so_hieu) VALUES('127367', '112/2017/NĐ-CP')")
    bc = ghep_noi.bao_cao(con, ids)
    assert bc["item_id_co_trong_sitemap"] == 4
    assert bc["url_id_so"] == 4
    assert (bc["co_so_hieu_trong_ghi_chu"], bc["slug_khop_so_hieu"]) == (3, 2)
    assert (bc["da_tai"], bc["doc_num_khop_so_hieu"], bc["ty_le_doc_num_khop"]) == (1, 1, 1.0)
    assert [x["id"] for x in bc["vi_du_lech"]] == ["12722"]
    md = ghep_noi.bang_markdown(bc)
    assert "| ItemID có trong sitemap | 4 (80.0%) |" in md
    assert "| Số hiệu ghi chú khớp slug | 2/3 (66.7%) |" in md


def test_bao_cao_rong(tmp_path: Path) -> None:
    bc = ghep_noi.bao_cao(dc.mo(tmp_path / "s.db"), {})
    assert bc["ty_le_item_id_co_trong_sitemap"] is None
    assert "–" in ghep_noi.bang_markdown(bc)
