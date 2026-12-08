"""crawl/fetch.py: mỗi quy tắc crawl ở CLAUDE.md mục 4.2 có ít nhất một test.

Không request nào ra ngoài: mọi request đi qua httpx.MockTransport, có ghi lại để kiểm.
"""

from __future__ import annotations

import contextlib
import gzip
import json
import sqlite3
from collections.abc import Callable
from datetime import datetime
from pathlib import Path

import httpx
import pytest

from crawl import __main__ as cli
from crawl import doi_chieu_vbpl as dc
from crawl import fetch as vc

VBPL = Path(__file__).parent / "fixtures" / "vbpl"
TRANG_MAU = gzip.decompress((VBPL / "127367.html.gz").read_bytes())
ROBOTS = (VBPL / "robots.txt").read_bytes()
LIEN_HE = "chu-du-an@example.com"
DEM = datetime(2026, 12, 7, 23, 0, tzinfo=vc.VN)
URL_VB = "https://vbpl.vn/van-ban/chi-tiet/nghi-dinh-so-112-2017-nd-cp-quy-dinh--127367"

Tra = httpx.Response | Callable[[httpx.Request], httpx.Response]


class MayChuGia:
    """Máy chủ giả: ánh xạ đường dẫn -> danh sách phản hồi lần lượt, ghi lại mọi request."""

    def __init__(self, routes: dict[str, Tra | list[Tra]]) -> None:
        self.routes = {k: v if isinstance(v, list) else [v] for k, v in routes.items()}
        self.requests: list[httpx.Request] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        ds = self.routes.get(request.url.path)
        if not ds:
            return httpx.Response(404, text="không có")
        r = ds.pop(0) if len(ds) > 1 else ds[0]
        return r(request) if callable(r) else r

    @property
    def paths(self) -> list[str]:
        return [r.url.path for r in self.requests]


def _crawler(
    tmp_path: Path,
    may_chu: MayChuGia,
    bay_gio: datetime = DEM,
    ngu: Callable[[float], None] = lambda s: None,
    **cfg: object,
) -> vc.Crawler:
    c = vc.CauHinh(lien_he=LIEN_HE, thu_muc=tmp_path / "vbpl", db=tmp_path / "state.db", **cfg)
    return vc.Crawler(c, transport=httpx.MockTransport(may_chu), ngu=ngu, bay_gio=lambda: bay_gio)


def _robots(noi_dung: bytes = ROBOTS) -> httpx.Response:
    return httpx.Response(200, content=noi_dung)


def _sitemap(*url: str) -> httpx.Response:
    dong = "".join(f"<url><loc>{u}</loc><lastmod>2026-11-30</lastmod></url>" for u in url)
    return httpx.Response(200, text=f"<urlset>{dong}</urlset>")


def _bang(con_path: Path, sql: str) -> list[tuple]:
    con = sqlite3.connect(con_path)
    try:
        return con.execute(sql).fetchall()
    finally:
        con.close()


# ---------- Quy tắc 1: phạm vi ----------


@pytest.mark.parametrize(
    "url",
    [
        "http://vbpl.vn/robots.txt",
        "https://thuvienphapluat.vn/van-ban/chi-tiet/x--1",
        "https://phapdien.moj.gov.vn/robots.txt",
        "https://vbpl-bientap-gateway.moj.gov.vn/robots.txt",
        "https://vbpl.vn.example.com/robots.txt",
        "https://vbpl.vn:8443/robots.txt",
        "https://vbpl.vn/api/van-ban/127367",
        "https://vbpl.vn/Pages/vbpq-toanvan.aspx?ItemID=1",
        "https://vbpl.vn/sitemap/0.xml",
        "https://vbpl.vn/sitemap/13.xml",
        "https://vbpl.vn/van-ban/chi-tiet/a/b",
        "https://vbpl.vn/",
    ],
)
def test_kiem_url_ngoai_pham_vi_khong_gui(tmp_path: Path, url: str) -> None:
    may_chu = MayChuGia({})
    c = _crawler(tmp_path, may_chu)
    with pytest.raises(ValueError):
        c.get(url)
    assert may_chu.requests == []


def test_kiem_url_robots_cam_thi_khong_tai_ke_ca_co_trong_sitemap(tmp_path: Path) -> None:
    robots = ROBOTS + b"\nDisallow: /van-ban/chi-tiet/cam\n"
    may_chu = MayChuGia({"/robots.txt": _robots(robots)})
    c = _crawler(tmp_path, may_chu)
    c.doc_robots()
    with pytest.raises(ValueError, match="robots"):
        c.get("https://vbpl.vn/van-ban/chi-tiet/cam--1")
    c.kiem_url(URL_VB)  # đường dẫn khác vẫn được phép
    assert may_chu.paths == ["/robots.txt"]


def test_robots_vbpl_that_cam_api_va_pages() -> None:
    # urllib.robotparser lấy quy tắc khớp đầu tiên ("Allow: /") nên cho phép cả hai: sai RFC 9309.
    r = vc.Robots.doc(ROBOTS.decode())
    assert not r.cho_phep("/api/van-ban/127367")
    assert not r.cho_phep("/Pages/vbpq-toanvan.aspx?ItemID=1")
    assert r.cho_phep("/van-ban/chi-tiet/x--127367")
    assert r.cho_phep("/sitemap/1.xml")


def test_robots_khop_dai_nhat_nhom_rieng_ky_tu_dai_dien() -> None:
    text = """
User-agent: *
Disallow: /

User-agent: Legal-RAG-v2
User-agent: bot-khac
Disallow: /van-ban/*/tam
Allow: /van-ban/chi-tiet/tam$
Disallow: /a
Allow: /a
Disallow:
"""
    r = vc.Robots.doc(text)
    assert r.cho_phep("/sitemap.xml")  # nhóm riêng thay hẳn nhóm "*"
    assert not r.cho_phep("/van-ban/chi-tiet/tam-1")
    assert r.cho_phep("/van-ban/chi-tiet/tam")  # dài hơn, có neo $
    assert r.cho_phep("/a/b")  # dài bằng nhau thì Allow thắng
    assert not vc.Robots.doc(text, ten="bot-la").cho_phep("/sitemap.xml")


@pytest.mark.parametrize(
    ("phan_hoi", "ma"),
    [
        (httpx.Response(500), vc.KHONG_ROBOTS),  # dừng phiên, không khóa đêm
        (httpx.Response(404), vc.CHAN),  # mã HTTP lạ
        (httpx.Response(403), vc.CHAN),
        (httpx.Response(301, headers={"location": "/x"}), vc.CHAN),
    ],
)
def test_robots_khong_doc_duoc_thi_dung(tmp_path: Path, phan_hoi: httpx.Response, ma: str) -> None:
    may_chu = MayChuGia({"/robots.txt": phan_hoi, "/sitemap.xml": _sitemap()})
    tk = _crawler(tmp_path, may_chu).chay()
    assert tk.ma_dung == ma
    assert (ma in vc.MA_KHONG_CHAY_LAI) is (ma == vc.CHAN)
    assert may_chu.paths == ["/robots.txt"]


def test_robots_loi_mang_thi_dung(tmp_path: Path) -> None:
    def mat_mang(req: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("mất mạng", request=req)

    may_chu = MayChuGia({"/robots.txt": mat_mang})
    tk = _crawler(tmp_path, may_chu).chay()
    assert tk.ma_dung == vc.KHONG_ROBOTS
    assert "robots.txt" in tk.ly_do_dung
    con = dc.mo(tmp_path / "state.db")
    assert vc.lan_dung_gan_nhat(con, DEM) is None  # chạy lại được trong đêm
    con.close()


def test_chi_gui_get(tmp_path: Path) -> None:
    may_chu = MayChuGia(
        {
            "/robots.txt": _robots(),
            "/sitemap.xml": httpx.Response(200, content=(VBPL / "sitemap_index.xml").read_bytes()),
            "/sitemap/1.xml": _sitemap(URL_VB),
            "/van-ban/chi-tiet/nghi-dinh-so-112-2017-nd-cp-quy-dinh--127367": httpx.Response(
                200, content=TRANG_MAU
            ),
        }
    )
    _crawler(tmp_path, may_chu).chay(chi_sitemap=[1])
    assert may_chu.requests
    assert {r.method for r in may_chu.requests} == {"GET"}


# ---------- Quy tắc 2: danh tính ----------


def test_user_agent_co_dinh_co_lien_he(tmp_path: Path) -> None:
    may_chu = MayChuGia({"/robots.txt": _robots()})
    c = _crawler(tmp_path, may_chu)
    c.doc_robots()
    c.get("https://vbpl.vn/robots.txt")
    ua = {r.headers["user-agent"] for r in may_chu.requests}
    assert ua == {f"legal-rag-v2 (du an ca nhan, phi thuong mai; lien he: {LIEN_HE})"}
    assert "Mozilla" not in ua.pop()


@pytest.mark.parametrize("lien_he", ["", "khong-phai-email"])
def test_thieu_crawl_contact_thi_tu_choi(tmp_path: Path, lien_he: str) -> None:
    with pytest.raises(SystemExit, match="CRAWL_CONTACT"):
        vc.Crawler(vc.CauHinh(lien_he=lien_he, db=tmp_path / "s.db"))


def test_main_thieu_crawl_contact_khong_gui_request(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("CRAWL_CONTACT", raising=False)
    monkeypatch.setattr(vc, "doc_env", lambda *a, **k: None)
    with pytest.raises(SystemExit, match="CRAWL_CONTACT"):
        cli.main(["--db", str(tmp_path / "s.db"), "--thu-muc", str(tmp_path / "vbpl"), "crawl"])


# ---------- Quy tắc 3: tốc độ ----------


def test_cho_nghi_4_den_6_giay_giua_hai_request(tmp_path: Path) -> None:
    ngu: list[float] = []
    may_chu = MayChuGia({"/robots.txt": _robots()})
    c = _crawler(tmp_path, may_chu, ngu=ngu.append)
    for _ in range(3):
        c.get("https://vbpl.vn/robots.txt")
    assert len(ngu) == 2  # request đầu không phải chờ
    assert all(3.9 < s <= 6.0 for s in ngu)


def test_mot_ket_noi_timeout_60s_gzip_khong_theo_chuyen_huong(tmp_path: Path) -> None:
    may_chu = MayChuGia({"/robots.txt": _robots()})
    c = _crawler(tmp_path, may_chu)
    c.get("https://vbpl.vn/robots.txt")
    assert may_chu.requests[0].headers["accept-encoding"] == "gzip"
    assert c.client.timeout.read == 60.0
    assert c.client.follow_redirects is False


# ---------- Quy tắc 4 và 6: chuyển hướng, bị chặn ----------


@pytest.mark.parametrize("ma", [301, 302, 307])
def test_3xx_thi_dung_khong_theo(tmp_path: Path, ma: int) -> None:
    dich = "https://vbpl.vn/challenge"
    may_chu = MayChuGia({"/robots.txt": httpx.Response(ma, headers={"location": dich})})
    c = _crawler(tmp_path, may_chu)
    with pytest.raises(vc.DungPhien) as e:
        c.get("https://vbpl.vn/robots.txt")
    assert e.value.ma == vc.CHAN
    assert may_chu.paths == ["/robots.txt"]


@pytest.mark.parametrize("ma", [403, 429])
def test_403_429_thi_dung_phien(tmp_path: Path, ma: int) -> None:
    may_chu = MayChuGia(
        {"/robots.txt": _robots(), "/sitemap.xml": httpx.Response(ma), "/sitemap/1.xml": _sitemap()}
    )
    tk = _crawler(tmp_path, may_chu).chay()
    assert tk.ma_dung == vc.CHAN
    assert f"HTTP {ma}" in tk.ly_do_dung
    assert may_chu.paths == ["/robots.txt", "/sitemap.xml"]
    assert _bang(tmp_path / "state.db", "SELECT ma_dung FROM phien") == [(vc.CHAN,)]


def test_trang_thu_thach_nho_thi_dung(tmp_path: Path) -> None:
    thu_thach = "<html><script src='/_fec_sbu/x.js'></script>Please complete the captcha</html>"
    may_chu = MayChuGia({"/robots.txt": httpx.Response(200, text=thu_thach)})
    with pytest.raises(vc.DungPhien, match="thử thách") as e:
        _crawler(tmp_path, may_chu).get("https://vbpl.vn/robots.txt")
    assert e.value.ma == vc.CHAN


def test_trang_that_co_script_recaptcha_khong_bi_coi_la_thu_thach(tmp_path: Path) -> None:
    assert b"recaptcha" in TRANG_MAU.lower()
    may_chu = MayChuGia(
        {
            "/van-ban/chi-tiet/nghi-dinh-so-112-2017-nd-cp-quy-dinh--127367": httpx.Response(
                200, content=TRANG_MAU
            )
        }
    )
    assert _crawler(tmp_path, may_chu).get(URL_VB).status_code == 200


# ---------- Quy tắc 6: lỗi liên tiếp ----------


def test_3_loi_5xx_lien_tiep_thi_dung(tmp_path: Path) -> None:
    may_chu = MayChuGia({"/robots.txt": httpx.Response(503)})
    c = _crawler(tmp_path, may_chu)
    for _ in range(2):
        with pytest.raises(httpx.HTTPStatusError):
            c.get("https://vbpl.vn/robots.txt")
    with pytest.raises(vc.DungPhien) as e:
        c.get("https://vbpl.vn/robots.txt")
    assert e.value.ma == vc.LOI


def test_3_loi_mang_lien_tiep_thi_dung(tmp_path: Path) -> None:
    def het_gio(req: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("hết giờ", request=req)

    c = _crawler(tmp_path, MayChuGia({"/robots.txt": het_gio}))
    for _ in range(2):
        with pytest.raises(httpx.ReadTimeout):
            c.get("https://vbpl.vn/robots.txt")
    with pytest.raises(vc.DungPhien, match="3 lỗi liên tiếp"):
        c.get("https://vbpl.vn/robots.txt")


def test_loi_xen_ke_thanh_cong_khong_dung(tmp_path: Path) -> None:
    loi, ok = httpx.Response(500), _robots()
    c = _crawler(tmp_path, MayChuGia({"/robots.txt": [loi, loi, ok, loi, loi, ok]}))
    for _ in range(6):
        with contextlib.suppress(httpx.HTTPStatusError):
            c.get("https://vbpl.vn/robots.txt")


def test_3_trang_lien_tiep_khong_tach_duoc_thi_dung(tmp_path: Path) -> None:
    # Trang 200, đủ lớn để không bị coi là thử thách, nhưng không có initialDoc.
    hong = httpx.Response(200, text="<html>" + "x" * 20000 + "</html>")
    urls = [f"https://vbpl.vn/van-ban/chi-tiet/nghi-dinh-so-{i}-2020-nd-cp--{i}" for i in range(5)]
    routes: dict[str, Tra | list[Tra]] = {"/robots.txt": _robots(), "/sitemap.xml": _sitemap()}
    routes |= {httpx.URL(u).path: hong for u in urls}
    may_chu = MayChuGia(routes)
    c = _crawler(tmp_path, may_chu)
    con = dc.mo(tmp_path / "state.db")
    dc.nap_sitemap(con, [str(_ghi_sitemap(tmp_path, urls))])
    con.close()
    tk = c.chay(sitemap=False)
    assert tk.ma_dung == vc.LOI
    assert tk.loi_tach == 3
    assert sum(p.startswith("/van-ban/") for p in may_chu.paths) == 3


def _ghi_sitemap(tmp_path: Path, urls: list[str]) -> Path:
    p = tmp_path / "sm.xml"
    p.write_text(_sitemap(*urls).text, encoding="utf-8")
    return p


# ---------- Quy tắc 5: giới hạn mỗi phiên ----------


@pytest.mark.parametrize("gio", [6, 12, 21])
def test_ngoai_khung_gio_thi_dung_khong_gui(tmp_path: Path, gio: int) -> None:
    may_chu = MayChuGia({"/robots.txt": _robots()})
    c = _crawler(tmp_path, may_chu, bay_gio=DEM.replace(hour=gio))
    with pytest.raises(vc.DungPhien) as e:
        c.get("https://vbpl.vn/robots.txt")
    assert e.value.ma == vc.NGOAI_GIO
    assert may_chu.requests == []


@pytest.mark.parametrize("gio", [22, 23, 0, 5])
def test_trong_khung_gio(tmp_path: Path, gio: int) -> None:
    may_chu = MayChuGia({"/robots.txt": _robots()})
    _crawler(tmp_path, may_chu, bay_gio=DEM.replace(hour=gio)).get("https://vbpl.vn/robots.txt")
    assert len(may_chu.requests) == 1


def test_ngoai_gio_toi_da_20_trang(tmp_path: Path) -> None:
    with pytest.raises(SystemExit, match="20"):
        _crawler(tmp_path, MayChuGia({}), ngoai_gio=True, toi_da=21)
    c = _crawler(
        tmp_path,
        MayChuGia({"/robots.txt": _robots()}),
        DEM.replace(hour=12),
        ngoai_gio=True,
        toi_da=20,
    )
    c.get("https://vbpl.vn/robots.txt")


def test_toi_da_so_trang_moi_phien(tmp_path: Path) -> None:
    urls = [f"https://vbpl.vn/van-ban/chi-tiet/luat-so-{i}-2020-qh14--{i}" for i in range(5)]
    may_chu = MayChuGia({"/robots.txt": _robots()})
    con = dc.mo(tmp_path / "state.db")
    dc.nap_sitemap(con, [str(_ghi_sitemap(tmp_path, urls))])
    con.close()
    _crawler(tmp_path, may_chu, toi_da=2).chay(sitemap=False)
    assert sum(p.startswith("/van-ban/") for p in may_chu.paths) == 2


def test_sitemap_timeout_chi_dung_phien(tmp_path: Path) -> None:
    def timeout(req: httpx.Request) -> httpx.Response:
        raise httpx.ConnectTimeout("hết giờ", request=req)

    may_chu = MayChuGia(
        {"/robots.txt": httpx.Response(200, content=ROBOTS), "/sitemap.xml": timeout}
    )
    tk = _crawler(tmp_path, may_chu).chay(sitemap=True)
    assert tk.ma_dung == vc.MANG
    assert may_chu.paths == ["/robots.txt", "/sitemap.xml"]  # không thử lại ngay
    con = dc.mo(tmp_path / "state.db")
    assert vc.lan_dung_gan_nhat(con, DEM) is None  # một lần mạng lỗi: chạy lại được
    con.close()


# ---------- Quy tắc 6: không chạy lại trong đêm ----------


def test_dem_crawl_qua_nua_dem() -> None:
    assert vc.dem_crawl(DEM) == vc.dem_crawl(DEM.replace(day=8, hour=5)) == DEM.date()
    assert vc.dem_crawl(DEM.replace(day=8, hour=22)) != DEM.date()


def _phien(db: Path, bat_dau: datetime, ma: str) -> None:
    con = dc.mo(db)
    con.execute(
        "INSERT INTO phien VALUES(?,?,?,?,?,?,?,?)",
        (bat_dau.isoformat(), bat_dau.isoformat(), 1, 0, 0, 0, f"lý do {ma}", ma),
    )
    con.commit()
    con.close()


@pytest.mark.parametrize(
    ("ma", "chan"), [(vc.CHAN, True), (vc.LOI, True), (vc.NGOAI_GIO, False), (vc.XONG, False)]
)
def test_lan_dung_gan_nhat_theo_ma(tmp_path: Path, ma: str, chan: bool) -> None:
    _phien(tmp_path / "s.db", DEM, ma)
    con = dc.mo(tmp_path / "s.db")
    sau_nua_dem = DEM.replace(day=8, hour=2)
    assert (vc.lan_dung_gan_nhat(con, sau_nua_dem) is not None) is chan
    assert vc.lan_dung_gan_nhat(con, DEM.replace(day=8, hour=23)) is None  # đêm sau chạy lại được
    con.close()


def test_main_da_bi_chan_trong_dem_thi_khong_gui_request(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _phien(tmp_path / "s.db", datetime.now(vc.VN), vc.CHAN)
    monkeypatch.setenv("CRAWL_CONTACT", LIEN_HE)
    monkeypatch.setattr(vc, "doc_env", lambda *a, **k: None)

    def khong_duoc_tao(*a: object, **k: object) -> None:
        raise AssertionError("không được tạo Crawler khi đã bị chặn trong đêm")

    monkeypatch.setattr(vc, "Crawler", khong_duoc_tao)
    goc = ["--db", str(tmp_path / "s.db"), "--thu-muc", str(tmp_path / "vbpl")]
    assert cli.main([*goc, "crawl"]) == 1
    assert cli.main([*goc, "sitemap"]) == 1


# ---------- Luồng đầy đủ ----------


def test_luong_day_du(tmp_path: Path) -> None:
    url_404 = "https://vbpl.vn/van-ban/chi-tiet/nghi-dinh-so-1-2020-nd-cp--200000"
    may_chu = MayChuGia(
        {
            "/robots.txt": _robots(),
            "/sitemap.xml": httpx.Response(200, content=(VBPL / "sitemap_index.xml").read_bytes()),
            "/sitemap/1.xml": _sitemap(URL_VB, url_404),
            httpx.URL(URL_VB).path: httpx.Response(200, content=TRANG_MAU),
        }
    )
    tk = _crawler(tmp_path, may_chu).chay(chi_sitemap=[1])

    assert tk.ma_dung == vc.XONG
    assert may_chu.paths == [
        "/robots.txt",
        "/sitemap.xml",
        "/sitemap/1.xml",
        httpx.URL(URL_VB).path,
        httpx.URL(url_404).path,
    ]
    assert (tk.trang, tk.khong_tim_thay, tk.loi_tach) == (1, 1, 0)

    thu_muc = tmp_path / "vbpl"
    assert (thu_muc / "sitemap" / "1.xml.gz").exists()
    assert gzip.decompress((thu_muc / "html" / "127367.html.gz").read_bytes()) == TRANG_MAU
    parsed = json.loads((thu_muc / "parsed" / "127367.json").read_text(encoding="utf-8"))
    assert parsed["nguon"] == "vbpl_gov"
    assert parsed["meta"]["docNum"] == "112/2017/NĐ-CP"
    assert "viewCount" not in parsed["meta"]
    assert parsed["url"] == URL_VB
    assert len(parsed["don_vi"]) == 122  # 119 đơn vị prov-*, mở đầu, phần cuối, phụ lục
    assert set(parsed["don_vi"][0]) == {"uuid", "thu_tu", "cap", "nhan", "text", "cha"}

    db = tmp_path / "state.db"
    assert _bang(db, "SELECT so_trang, ma_dung FROM phien") == [(1, vc.XONG)]
    assert _bang(db, "SELECT id_vb, loai FROM thay_doi ORDER BY loai") == [
        ("200000", "404"),
        ("127367", "lan_dau"),
    ]
    # Chỉ nạp 1/12 sitemap: không đánh dấu URL nào biến mất.
    assert _bang(db, "SELECT count(*) FROM url WHERE bien_mat=1") == [(0,)]


def test_hai_lan_loi_mang_trong_dem_thi_khoa(tmp_path: Path) -> None:
    db = tmp_path / "s.db"
    _phien(db, DEM, vc.KHONG_ROBOTS)
    con = dc.mo(db)
    assert vc.lan_dung_gan_nhat(con, DEM.replace(hour=23, minute=30)) is None
    con.close()
    _phien(db, DEM.replace(hour=23, minute=10), vc.MANG)
    con = dc.mo(db)
    khoa = vc.lan_dung_gan_nhat(con, DEM.replace(day=8, hour=1))
    assert khoa is not None and "2 lần" in khoa[1]
    assert vc.lan_dung_gan_nhat(con, DEM.replace(day=8, hour=23)) is None  # đêm sau chạy lại được
    con.close()


def test_giu_mot_ket_noi_lau_hon_thoi_gian_nghi() -> None:
    cfg = vc.CauHinh(lien_he="a@b.c")
    assert cfg.giu_ket_noi > cfg.nghi + cfg.nghi_ngau_nhien
    c = vc.Crawler(cfg)
    pool = c.client._transport._pool  # type: ignore[attr-defined]
    assert pool._keepalive_expiry == cfg.giu_ket_noi
    assert pool._max_connections == 1
    c.client.close()
