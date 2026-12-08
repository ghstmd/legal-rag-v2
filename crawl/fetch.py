"""Crawler vbpl.vn: mọi request ra mạng đi qua `Crawler.get`, nơi áp các quy tắc ở CLAUDE.md 4.2.

Mỗi quy tắc nằm ở một chỗ có tên rõ ràng và có test trong tests/test_fetch.py:
  1. Phạm vi: `Crawler.kiem_url`, `Robots` (RFC 9309).
  2. Danh tính: `CauHinh.user_agent`, cần CRAWL_CONTACT.
  3. Tốc độ: `Crawler.cho`, một kết nối, timeout 60 s.
  4. Không vượt chống bot: không theo chuyển hướng, không đụng cookie.
  5. Giới hạn phiên: `Crawler.kiem_gio`, `CauHinh.toi_da`.
  6. Dừng phiên: `DungPhien`, `lan_dung_gan_nhat`.

Luồng một phiên (`Crawler.chay`):
  1. Đọc robots.txt. Không đọc được thì dừng.
  2. (tùy chọn) Tải sitemap trung ương (/sitemap/1..12.xml), lưu bản gốc nén, nạp vào
     vbpl_state.db (doi_chieu_vbpl.nap_sitemap): biết URL nào mới, URL nào đổi lastmod.
  3. (tùy chọn) Lấy hàng đợi ưu tiên (doi_chieu_vbpl.ke_hoach), tải lần lượt tới khi hết số trang
     cho phép. Mỗi trang: lưu bản gốc nén, tách (parse.tach_trang), so mã băm
     (doi_chieu_vbpl.nap_trang_da_tach), ghi parsed/{id}.json.
  4. Gặp tín hiệu bị chặn (403, 429, 3xx, captcha) hoặc 3 lỗi liên tiếp thì dừng cả phiên, ghi lý
     do vào bảng phien; không chạy lại trong đêm đó.

Lệnh chạy nằm ở crawl/__main__.py (make crawl-sitemap, make crawl).
"""

from __future__ import annotations

import gzip
import os
import random
import re
import sqlite3
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any
from urllib.parse import urlparse
from zoneinfo import ZoneInfo

import httpx

from crawl import doi_chieu_vbpl as dc
from crawl import parse

ROOT = Path(__file__).resolve().parent.parent
VN = ZoneInfo("Asia/Ho_Chi_Minh")

HOST = "vbpl.vn"
BASE = f"https://{HOST}"
# Quy tắc 1: chỉ các đường dẫn này. Mọi URL khác bị từ chối trước khi gửi.
DUONG_DAN_CHO_PHEP = (
    re.compile(r"^/robots\.txt$"),
    re.compile(r"^/sitemap\.xml$"),
    re.compile(r"^/sitemap/([1-9]|1[0-2])\.xml$"),  # chỉ trung ương; 13–36 là địa phương
    re.compile(r"^/van-ban/chi-tiet/[^/]+$"),
)
# Dấu hiệu trang thử thách thay cho nội dung. Trang thật cũng tải script reCAPTCHA, nên chỉ coi là
# thử thách khi trang nhỏ bất thường.
DAU_HIEU_THU_THACH = re.compile(r"captcha|challenge|xác minh bảo mật", re.I)
TRANG_NHO = 5000

# Mã dừng ghi vào bảng phien. CHAN và LOI là quy tắc 6: không chạy lại trong đêm đó.
CHAN = "chan"  # 403, 429, 3xx, mã HTTP lạ, trang thử thách
LOI = "loi"  # 3 lỗi liên tiếp
# Không đọc được robots.txt (lỗi mạng, 5xx): dừng phiên, không khóa đêm (CLAUDE.md 4.2, quy tắc 1).
# robots.txt trả 403, 429, 3xx thì vẫn là CHAN.
KHONG_ROBOTS = "khong_robots"
# Lỗi mạng (timeout, mất kết nối) khi tải robots/sitemap: dừng phiên, chưa khóa đêm.
MANG = "mang"
# Đến lần dừng thứ hai vì mạng trong cùng một đêm thì coi như máy chủ có thể đang lặng lẽ chặn:
# khóa đêm, không gõ cửa tiếp.
MA_MANG = (KHONG_ROBOTS, MANG)
SO_LAN_MANG_TOI_DA = 2
NGOAI_GIO = "ngoai_gio"
XONG = "xong"
NGOAI_LE = "ngoai_le"  # lỗi trong code của mình, không phải tín hiệu từ máy chủ
MA_KHONG_CHAY_LAI = (CHAN, LOI)


class DungPhien(Exception):
    """Dừng cả phiên. Với mã CHAN hoặc LOI thì không thử lại trong đêm đó."""

    def __init__(self, ly_do: str, ma: str = CHAN) -> None:
        super().__init__(ly_do)
        self.ma = ma


class KhongTimThay(Exception):
    """Trang văn bản trả 404 (đã gỡ hoặc đổi id): ghi nhận rồi đi tiếp, không dừng phiên."""


TEN_BOT = "legal-rag-v2"


@dataclass
class Robots:
    """robots.txt theo RFC 9309: quy tắc khớp dài nhất thắng, Allow thắng khi dài bằng nhau.

    Không dùng urllib.robotparser: nó lấy quy tắc khớp đầu tiên, nên với robots.txt của vbpl.vn
    (dòng đầu là "Allow: /") nó cho phép cả /api/ và /Pages/.
    """

    quy_tac: list[tuple[bool, str]]  # (cho phép, mẫu đường dẫn)

    @classmethod
    def doc(cls, text: str, ten: str = TEN_BOT) -> Robots:
        nhom: list[tuple[list[str], list[tuple[bool, str]]]] = []
        dang_doc_agent = False
        for dong in text.splitlines():
            dong = dong.split("#", 1)[0].strip()
            if ":" not in dong:
                continue
            k, v = (x.strip() for x in dong.split(":", 1))
            k = k.lower()
            if k == "user-agent":
                if not dang_doc_agent:
                    nhom.append(([], []))
                nhom[-1][0].append(v.lower())
                dang_doc_agent = True
            elif k in ("allow", "disallow") and nhom:
                dang_doc_agent = False
                if v:  # "Disallow:" rỗng nghĩa là không cấm gì
                    nhom[-1][1].append((k == "allow", v))
        rieng = [q for agents, q in nhom if ten.lower() in agents]
        chung = [q for agents, q in nhom if "*" in agents]
        return cls([r for q in (rieng or chung) for r in q])

    def cho_phep(self, duong_dan: str) -> bool:
        tot_nhat: tuple[int, bool] = (-1, True)
        for cho, mau in self.quy_tac:
            if _khop_robots(mau, duong_dan):
                tot_nhat = max(tot_nhat, (len(mau), cho))
        return tot_nhat[1]


def _khop_robots(mau: str, duong_dan: str) -> bool:
    neo = mau.endswith("$")
    rx = ".*".join(re.escape(x) for x in mau.rstrip("$").split("*")) + ("$" if neo else "")
    return re.match(rx, duong_dan) is not None


@dataclass
class CauHinh:
    lien_he: str
    thu_muc: Path = ROOT / "data" / "crawl" / "vbpl"
    db: Path = ROOT / "data" / "crawl" / "vbpl_state.db"
    nghi: float = 4.0  # Quy tắc 3: nghỉ giữa hai request
    nghi_ngau_nhien: float = 2.0
    timeout: float = 60.0
    timeout_ket_noi: float = 20.0  # mở kết nối TCP/TLS; quá thì là lỗi mạng, không đợi tới 60 s
    # Giữ một kết nối keep-alive suốt phiên. Mặc định của httpx là 5 s, ngắn hơn thời gian nghỉ,
    # nên mỗi request mở kết nối mới; vbpl.vn bỏ lặng kết nối mới mở dồn dập từ cùng một IP.
    giu_ket_noi: float = 60.0
    toi_da: int = 2000  # Quy tắc 5: số trang văn bản tối đa mỗi phiên
    gio_bat_dau: int = 22  # Quy tắc 5: khung giờ, giờ Việt Nam
    gio_ket_thuc: int = 6
    ngoai_gio: bool = False  # cho phép chạy ngoài khung giờ (chỉ để thử, toi_da <= 20)
    loi_lien_tiep_toi_da: int = 3

    @property
    def user_agent(self) -> str:
        # Quy tắc 2: User-Agent cố định, có liên hệ. Không giả trình duyệt.
        return f"{TEN_BOT} (du an ca nhan, phi thuong mai; lien he: {self.lien_he})"


@dataclass
class ThongKe:
    request: int = 0
    trang: int = 0
    byte: int = 0
    trang_doi: int = 0
    loi_tach: int = 0
    khong_tim_thay: int = 0
    id_loi_tach: list[str] = field(default_factory=list)
    sitemap: dict[str, int] = field(default_factory=dict)
    ly_do_dung: str = "lỗi trong code crawler"
    ma_dung: str = NGOAI_LE
    chi_tiet: list[dict[str, Any]] = field(default_factory=list)


class Crawler:
    def __init__(
        self,
        cfg: CauHinh,
        transport: httpx.BaseTransport | None = None,
        ngu: Callable[[float], None] = time.sleep,
        bay_gio: Callable[[], datetime] = lambda: datetime.now(VN),
    ) -> None:
        if not cfg.lien_he or "@" not in cfg.lien_he:
            raise SystemExit("Thiếu CRAWL_CONTACT (email liên hệ) trong .env: không chạy crawl.")
        if cfg.ngoai_gio and cfg.toi_da > 20:
            raise SystemExit("--ngoai-gio chỉ dùng để thử, với --toi-da tối đa 20.")
        self.cfg = cfg
        self.ngu = ngu
        self.bay_gio = bay_gio
        self.tk = ThongKe()
        self._lan_cuoi: float | None = None
        self._loi_lien_tiep = 0
        self._robots: Robots | None = None
        # Quy tắc 4: một client, một kết nối, giữ cookie trong phiên như client bình thường.
        # Không đọc hay sửa cookie của lớp chống bot.
        self.client = httpx.Client(
            transport=transport,
            headers={
                "User-Agent": cfg.user_agent,
                "Accept": "text/html,application/xml;q=0.9,*/*;q=0.5",
                "Accept-Language": "vi",
                "Accept-Encoding": "gzip",
            },
            timeout=httpx.Timeout(cfg.timeout, connect=cfg.timeout_ket_noi),
            follow_redirects=False,
            limits=httpx.Limits(
                max_connections=1, max_keepalive_connections=1, keepalive_expiry=cfg.giu_ket_noi
            ),
        )

    # ------------------------------------------------------------------ quy tắc

    def kiem_url(self, url: str) -> None:
        """Quy tắc 1: đúng host, đúng đường dẫn, robots.txt cho phép. Sai thì không gửi."""
        u = urlparse(url)
        if u.scheme != "https" or u.hostname != HOST or u.port not in (None, 443):
            raise ValueError(f"ngoài phạm vi crawl: {url}")
        if not any(p.match(u.path) for p in DUONG_DAN_CHO_PHEP):
            raise ValueError(f"đường dẫn không được phép: {u.path}")
        duong_dan = u.path + (f"?{u.query}" if u.query else "")
        if self._robots is not None and not self._robots.cho_phep(duong_dan):
            raise ValueError(f"robots.txt không cho phép: {u.path}")

    def kiem_gio(self) -> None:
        """Quy tắc 5: chỉ chạy trong khung giờ (qua nửa đêm)."""
        if self.cfg.ngoai_gio:
            return
        h = self.bay_gio().hour
        if not (h >= self.cfg.gio_bat_dau or h < self.cfg.gio_ket_thuc):
            raise DungPhien(
                f"ngoài khung giờ {self.cfg.gio_bat_dau}:00–{self.cfg.gio_ket_thuc}:00"
                " giờ Việt Nam",
                NGOAI_GIO,
            )

    def cho(self) -> None:
        """Quy tắc 3: nghỉ đủ lâu giữa hai request, tính từ lúc request trước kết thúc."""
        if self._lan_cuoi is None:
            return
        can = self.cfg.nghi + random.uniform(0, self.cfg.nghi_ngau_nhien)
        da = time.monotonic() - self._lan_cuoi
        if da < can:
            self.ngu(can - da)

    def get(self, url: str) -> httpx.Response:
        """Mọi request đi qua đây. Chỉ GET (quy tắc 1). Áp quy tắc dừng (quy tắc 6)."""
        self.kiem_url(url)
        self.kiem_gio()
        self.cho()
        duong_dan = urlparse(url).path
        try:
            r = self.client.get(url)
        except httpx.HTTPError as e:
            self._ghi_loi(f"lỗi mạng: {type(e).__name__}")
            raise
        finally:
            self._lan_cuoi = time.monotonic()
            self.tk.request += 1

        if r.status_code in (403, 429):
            raise DungPhien(f"HTTP {r.status_code} ở {duong_dan}: bị chặn hoặc quá nhanh")
        if 300 <= r.status_code < 400:
            raise DungPhien(f"bị chuyển hướng ({r.status_code}) tới {r.headers.get('location')}")
        if r.status_code >= 500:
            self._ghi_loi(f"HTTP {r.status_code}")
            r.raise_for_status()
        if r.status_code == 404 and duong_dan.startswith("/van-ban/"):
            raise KhongTimThay(url)
        if r.status_code != 200:
            raise DungPhien(f"HTTP {r.status_code} ở {duong_dan}")
        if len(r.content) < TRANG_NHO and DAU_HIEU_THU_THACH.search(r.text):
            raise DungPhien(f"trang thử thách hoặc captcha ở {duong_dan}")
        self.tk.byte += int(r.headers.get("content-length") or 0) or len(r.content)
        # Trang văn bản chỉ tính là thành công khi tách được (tai_trang), không phải khi nhận 200.
        if not duong_dan.startswith("/van-ban/"):
            self._loi_lien_tiep = 0
        return r

    def _ghi_loi(self, mo_ta: str) -> None:
        self._loi_lien_tiep += 1
        if self._loi_lien_tiep >= self.cfg.loi_lien_tiep_toi_da:
            raise DungPhien(f"{self._loi_lien_tiep} lỗi liên tiếp, lần cuối: {mo_ta}", LOI)

    # ------------------------------------------------------------------ các bước

    def doc_robots(self) -> None:
        url = f"{BASE}/robots.txt"
        try:
            r = self.get(url)
        except httpx.HTTPError as e:
            raise DungPhien(f"không đọc được robots.txt: {type(e).__name__}", KHONG_ROBOTS) from e
        self._robots = Robots.doc(r.text)

    def tai_sitemap(self, con: sqlite3.Connection, chi_so: list[int] | None = None) -> dict:
        r = self.get(f"{BASE}/sitemap.xml")
        locs = re.findall(r"<loc>\s*(.*?)\s*</loc>", r.text)
        trung_uong = [u for u in locs if re.search(r"/sitemap/([1-9]|1[0-2])\.xml$", u)]
        if chi_so:
            trung_uong = [u for u in trung_uong if int(re.search(r"(\d+)\.xml$", u)[1]) in chi_so]
        thu_muc = self.cfg.thu_muc / "sitemap"
        thu_muc.mkdir(parents=True, exist_ok=True)
        files = []
        for u in trung_uong:
            r = self.get(u)
            p = thu_muc / (Path(urlparse(u).path).name + ".gz")
            p.write_bytes(gzip.compress(r.content))
            files.append(str(p))
        self.tk.sitemap = dc.nap_sitemap(con, files, day_du=len(trung_uong) == 12)
        self.tk.sitemap["file"] = len(files)
        return self.tk.sitemap

    def tai_trang(self, con: sqlite3.Connection, url: str) -> dict[str, Any]:
        vb_id = dc.tach_url(url)[0]
        r = self.get(url)
        html_dir = self.cfg.thu_muc / "html"
        html_dir.mkdir(parents=True, exist_ok=True)
        (html_dir / f"{vb_id}.html.gz").write_bytes(gzip.compress(r.content))
        try:
            doc, dv, noi_dung = parse.tach_trang(r.content.decode("utf-8", errors="replace"))
            kq = dc.nap_trang_da_tach(con, vb_id, doc, dv, noi_dung)
        except (
            ValueError
        ) as e:  # không có initialDoc, id lệch: trang lỗi, bị chặn ngầm, đổi cấu trúc
            self.tk.loi_tach += 1
            self.tk.id_loi_tach.append(vb_id)
            self._ghi_loi(f"không tách được {vb_id}: {e}")
            return {"id": vb_id, "loai": "loi_tach", "loi": str(e)}
        self._loi_lien_tiep = 0
        parse.ghi_parsed(self.cfg.thu_muc / "parsed", vb_id, url, doc, dv)
        self.tk.trang += 1
        if kq["loai"] != "khong_doi":
            self.tk.trang_doi += 1
        return kq

    def chay(
        self,
        sitemap: bool = True,
        trang: bool = True,
        chi_sitemap: list[int] | None = None,
        in_ra: Callable[[str], None] = print,
    ) -> ThongKe:
        """Một phiên: robots.txt, rồi sitemap (nếu `sitemap`), rồi hàng đợi (nếu `trang`)."""
        con = dc.mo(self.cfg.db)
        bat_dau = dc.bay_gio()
        try:
            self.doc_robots()
            if sitemap:
                self.tai_sitemap(con, chi_sitemap)
            hang_doi = dc.ke_hoach(con, self.cfg.toi_da) if trang else []
            for url, ly_do in hang_doi:
                try:
                    kq = self.tai_trang(con, url)
                except httpx.HTTPError:
                    continue  # đã tính vào lỗi liên tiếp; đủ 3 lần thì DungPhien
                except KhongTimThay:
                    self.tk.khong_tim_thay += 1
                    con.execute(
                        "INSERT INTO thay_doi VALUES(?,?,?,?)",
                        (dc.tach_url(url)[0], dc.bay_gio(), "404", "{}"),
                    )
                    con.commit()
                    continue
                kq["ly_do"] = ly_do
                self.tk.chi_tiet.append(kq)
                in_ra(f"[{self.tk.trang:4d}] {kq['loai']:10} {kq.get('so_hieu') or kq['id']}")
            self.tk.ly_do_dung, self.tk.ma_dung = "xong", XONG
        except DungPhien as e:
            self.tk.ly_do_dung, self.tk.ma_dung = str(e), e.ma
        except httpx.HTTPError as e:  # lỗi mạng hoặc 5xx khi tải sitemap, chưa đủ 3 lần
            self.tk.ly_do_dung, self.tk.ma_dung = f"lỗi mạng: {type(e).__name__}", MANG
        finally:
            con.execute(
                "INSERT INTO phien VALUES(?,?,?,?,?,?,?,?)",
                (
                    bat_dau,
                    dc.bay_gio(),
                    self.tk.request,
                    self.tk.trang,
                    self.tk.trang_doi,
                    self.tk.byte,
                    self.tk.ly_do_dung,
                    self.tk.ma_dung,
                ),
            )
            con.commit()
            con.close()
            self.client.close()
        return self.tk


def dem_crawl(luc: datetime) -> date:
    """Đêm crawl theo giờ Việt Nam: 22:00 ngày D tới 06:00 ngày D+1 đều thuộc đêm D.

    Lấy mốc giữa trưa để một lần thử ban ngày với --ngoai-gio cũng thuộc đúng một đêm.
    """
    luc = luc.astimezone(VN)
    return (luc - timedelta(days=1)).date() if luc.hour < 12 else luc.date()


def lan_dung_gan_nhat(
    con: sqlite3.Connection, bay_gio: datetime | None = None
) -> tuple[str, str] | None:
    """Lần dừng theo quy tắc 6 trong đêm crawl hiện tại, nếu có: khi đó không chạy lại.

    Khóa đêm khi có một lần dừng CHAN/LOI, hoặc từ lần dừng vì mạng thứ SO_LAN_MANG_TOI_DA.
    """
    dem = dem_crawl(bay_gio or datetime.now(VN))
    ma = (*MA_KHONG_CHAY_LAI, *MA_MANG)
    dau_hoi = ",".join("?" * len(ma))
    rows = con.execute(
        f"SELECT bat_dau, ly_do_dung, ma_dung FROM phien WHERE ma_dung IN ({dau_hoi})"
        " ORDER BY bat_dau DESC",
        ma,
    ).fetchall()
    trong_dem = [r for r in rows if dem_crawl(datetime.fromisoformat(r[0])) == dem]
    for bat_dau, ly_do, m in trong_dem:
        if m in MA_KHONG_CHAY_LAI:
            return bat_dau, ly_do
    mang = [r for r in trong_dem if r[2] in MA_MANG]
    if len(mang) >= SO_LAN_MANG_TOI_DA:
        bat_dau, ly_do, _ = mang[0]
        return bat_dau, f"{len(mang)} lần không kết nối được, lần cuối: {ly_do}"
    return None


def doc_env(path: Path = ROOT / ".env") -> None:
    """Nạp .env vào os.environ (không ghi đè biến đã có)."""
    if not path.exists():
        return
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            k, v = line.split("=", 1)
            os.environ.setdefault(k.strip(), v.strip().strip('"').strip("'"))
