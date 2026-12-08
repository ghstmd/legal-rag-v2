"""crawl/__main__.py: các lệnh make crawl-*, qua máy chủ giả (không request ra ngoài)."""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path

import httpx
import pytest

from crawl import __main__ as cli
from crawl import fetch, ghep_noi
from tests.test_fetch import DEM, LIEN_HE, ROBOTS, TRANG_MAU, URL_VB, MayChuGia
from tests.test_ghep_noi import ghi_phap_dien
from tests.vbpl_mau import VBPL


@pytest.fixture
def moi_truong(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> dict:
    """Máy chủ giả, giờ trong khung 22:00–06:00, legal.db và parquet pháp điển nhỏ."""
    url_khac = "https://vbpl.vn/van-ban/chi-tiet/luat-so-5-2020-qh14-x--200"
    sitemap = "".join(
        f"<url><loc>{u}</loc><lastmod>2026-11-30</lastmod></url>" for u in (URL_VB, url_khac)
    )
    may_chu = MayChuGia(
        {
            "/robots.txt": httpx.Response(200, content=ROBOTS),
            "/sitemap.xml": httpx.Response(200, content=(VBPL / "sitemap_index.xml").read_bytes()),
            "/sitemap/1.xml": httpx.Response(200, text=f"<urlset>{sitemap}</urlset>"),
            httpx.URL(URL_VB).path: httpx.Response(200, content=TRANG_MAU),
            httpx.URL(url_khac).path: httpx.Response(404),
        }
    )
    goc = fetch.Crawler
    monkeypatch.setattr(
        fetch,
        "Crawler",
        lambda cfg: goc(
            cfg, transport=httpx.MockTransport(may_chu), ngu=lambda s: None, bay_gio=lambda: DEM
        ),
    )
    monkeypatch.setattr(fetch, "doc_env", lambda *a, **k: None)
    monkeypatch.setenv("CRAWL_CONTACT", LIEN_HE)

    legal = tmp_path / "legal.db"
    lg = sqlite3.connect(legal)
    lg.execute("CREATE TABLE documents (so_hieu TEXT)")
    lg.execute("INSERT INTO documents VALUES ('5/2020/QH14')")
    lg.commit()
    lg.close()
    pd = ghi_phap_dien(tmp_path / "hf" / "documents")
    monkeypatch.setattr(ghep_noi, "thu_muc_phap_dien", lambda *a: pd)
    goc_args = ["--db", str(tmp_path / "s.db"), "--thu-muc", str(tmp_path / "vbpl")]
    return {"may_chu": may_chu, "args": [*goc_args, "--legal-db", str(legal)], "tmp": tmp_path}


def test_sitemap_roi_crawl(moi_truong: dict, capsys: pytest.CaptureFixture[str]) -> None:
    a, may_chu = moi_truong["args"], moi_truong["may_chu"]
    assert cli.main([*a, "sitemap", "--chi", "1"]) == 0
    out = capsys.readouterr().out
    assert "Sitemap 1 file, 2 URL: mới 2" in out
    assert "'item_id': 1" in out and "'slug': 1" in out  # 127367 theo ItemID, 200 theo slug
    assert not any(p.startswith("/van-ban/") for p in may_chu.paths)  # sitemap không tải trang

    may_chu.requests.clear()
    assert cli.main([*a, "crawl", "--toi-da", "5"]) == 0
    out = capsys.readouterr().out
    assert may_chu.paths[0] == "/robots.txt"  # mỗi phiên đọc lại robots.txt
    assert "sitemap.xml" not in " ".join(may_chu.paths)
    assert "trang 1 | đổi 1 | lỗi tách 0 | 404 1" in out
    assert "Dừng vì: xong (xong)" in out
    assert (moi_truong["tmp"] / "vbpl" / "parsed" / "127367.json").exists()

    assert cli.main([*a, "thong-ke"]) == 0
    tk = json.loads(capsys.readouterr().out)
    assert tk["da_tai"] == 1
    assert tk["khop_legal"] == {"item_id": 1, "slug": 1}
    assert [p["ma_dung"] for p in tk["phien"]] == ["xong", "xong"]


def test_bi_chan_thi_bao_chu_du_an(moi_truong: dict, capsys: pytest.CaptureFixture[str]) -> None:
    moi_truong["may_chu"].routes["/sitemap.xml"] = [httpx.Response(403)]
    assert cli.main([*moi_truong["args"], "sitemap"]) == 1
    out = capsys.readouterr().out
    assert "HTTP 403" in out and "báo chủ dự án" in out
    assert cli.main([*moi_truong["args"], "crawl"]) == 1  # không chạy lại trong đêm
    assert "Không chạy lại" in capsys.readouterr().out
    assert moi_truong["may_chu"].paths == ["/robots.txt", "/sitemap.xml"]


def test_ngoai_gio_toi_da_mac_dinh_bi_tu_choi(moi_truong: dict) -> None:
    with pytest.raises(SystemExit, match="20"):
        cli.main([*moi_truong["args"], "crawl", "--ngoai-gio"])
    assert moi_truong["may_chu"].requests == []


def test_lenh_offline(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    a = ["--db", str(tmp_path / "s.db"), "--legal-db", str(tmp_path / "khong-co.db")]
    assert cli.main([*a, "da-co"]) == 1
    assert cli.main([*a, "nap-trang", "127367", str(VBPL / "127367.html.gz")]) == 0
    assert '"loai": "lan_dau"' in capsys.readouterr().out
    assert cli.main([*a, "ke-hoach"]) == 0


def test_het_khung_gio_giua_chung_la_ket_thuc_binh_thuong(
    moi_truong: dict, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    a = moi_truong["args"]
    assert cli.main([*a, "sitemap", "--chi", "1"]) == 0
    # robots.txt và trang đầu lúc 05:59, trang sau đã 06:00.
    gio = iter([DEM.replace(hour=5, minute=59)] * 2 + [DEM.replace(hour=6)] * 5)
    tao = fetch.Crawler
    monkeypatch.setattr(fetch, "Crawler", lambda cfg: _voi_gio(tao(cfg), lambda: next(gio)))
    assert cli.main([*a, "crawl"]) == 0
    out = capsys.readouterr().out
    assert "trang 1 |" in out
    assert "(ngoai_gio)" in out


def _voi_gio(c: fetch.Crawler, bay_gio: object) -> fetch.Crawler:
    c.bay_gio = bay_gio  # type: ignore[assignment]
    return c
