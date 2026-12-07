"""Ví dụ crawler vbpl.vn: bản tối giản nhưng đúng mọi quy tắc ở mục "Giai đoạn 4" của CLAUDE.md.

Đây là điểm xuất phát cho D1, không phải bản cuối. Mỗi quy tắc nằm ở một chỗ có tên rõ ràng, để
D1 tách ra thành crawl/fetch.py; mỗi quy tắc có test cùng tên trong tests/test_vi_du_crawl.py.

Luồng một phiên:
  1. Đọc robots.txt. Không đọc được thì dừng.
  2. Tải sitemap trung ương (/sitemap/1..12.xml), lưu bản gốc nén, nạp vào vbpl_state.db
     (doi_chieu_vbpl.nap_sitemap): biết URL nào mới, URL nào đổi lastmod.
  3. Lấy hàng đợi ưu tiên (doi_chieu_vbpl.ke_hoach), tải lần lượt tới khi hết số trang cho phép.
     Mỗi trang: lưu bản gốc nén, nạp vào vbpl_state.db (doi_chieu_vbpl.nap_trang: so mã băm,
     biết điều, khoản nào đổi), ghi bản đã tách ra parsed/{id}.json.
  4. Gặp tín hiệu bị chặn (403, 429, 3xx, captcha) hoặc 3 lỗi liên tiếp thì dừng cả phiên, ghi lý
     do; không chạy lại trong đêm đó.

Chạy thử (cần CRAWL_CONTACT trong .env, ví dụ email của bạn):
  uv run python -m crawl.vi_du_crawl --sitemap 1 --toi-da 5 --ngoai-gio
  uv run python -m crawl.vi_du_crawl --bo-qua-sitemap --toi-da 20      # trong khung 22:00–06:00
"""

from __future__ import annotations

import argparse
import gzip
import json
import os
import random
import re
import sqlite3
import sys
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
LOI = "loi"  # 3 lỗi liên tiếp, không đọc được robots.txt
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
            timeout=cfg.timeout,
            follow_redirects=False,
            limits=httpx.Limits(max_connections=1, max_keepalive_connections=1),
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
            raise DungPhien(f"không đọc được robots.txt: {type(e).__name__}", LOI) from e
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
        kq = dc.nap_sitemap(con, files, day_du=len(trung_uong) == 12)
        print(f"Sitemap {len(files)} file: {kq}")
        return kq

    def tai_trang(self, con: sqlite3.Connection, url: str) -> dict[str, Any]:
        vb_id = dc.tach_url(url)[0]
        r = self.get(url)
        html_dir = self.cfg.thu_muc / "html"
        html_dir.mkdir(parents=True, exist_ok=True)
        p = html_dir / f"{vb_id}.html.gz"
        p.write_bytes(gzip.compress(r.content))
        try:
            kq = dc.nap_trang(con, vb_id, p)
        except ValueError as e:  # không có initialDoc: trang lỗi, bị chặn ngầm hoặc đổi cấu trúc
            self.tk.loi_tach += 1
            self._ghi_loi(f"không tách được {vb_id}: {e}")
            return {"id": vb_id, "loai": "loi_tach", "loi": str(e)}
        self._loi_lien_tiep = 0
        self._ghi_parsed(vb_id, p)
        self.tk.trang += 1
        if kq["loai"] != "khong_doi":
            self.tk.trang_doi += 1
        return kq

    def _ghi_parsed(self, vb_id: str, file: Path) -> None:
        """Bản đã tách cho bước build (D2): metadata đã lọc và danh sách đơn vị."""
        doc, dv, _ = dc.tach_trang(dc.doc_file(file))
        giu = {k: doc.get(k) for k in (*dc.TRUONG_META, "id", "reviewStatus")}
        out = {
            "id": vb_id,
            "nguon": "vbpl_gov",
            "meta": giu,
            "don_vi": [
                {"uuid": d.uuid, "thu_tu": d.thu_tu, "cap": d.cap, "nhan": d.nhan, "text": d.text}
                for d in dv
            ],
        }
        d = self.cfg.thu_muc / "parsed"
        d.mkdir(parents=True, exist_ok=True)
        (d / f"{vb_id}.json").write_text(json.dumps(out, ensure_ascii=False), encoding="utf-8")

    def chay(self, bo_qua_sitemap: bool = False, chi_sitemap: list[int] | None = None) -> ThongKe:
        con = dc.mo(self.cfg.db)
        tao_bang_phien(con)
        bat_dau = dc.bay_gio()
        try:
            self.doc_robots()
            if not bo_qua_sitemap:
                self.tai_sitemap(con, chi_sitemap)
            for url, ly_do in dc.ke_hoach(con, self.cfg.toi_da):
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
                print(f"[{self.tk.trang:4d}] {kq['loai']:10} {kq.get('so_hieu') or kq['id']}")
            self.tk.ly_do_dung, self.tk.ma_dung = "xong", XONG
        except DungPhien as e:
            self.tk.ly_do_dung, self.tk.ma_dung = str(e), e.ma
        except httpx.HTTPError as e:  # lỗi mạng khi tải sitemap, chưa đủ 3 lần
            self.tk.ly_do_dung, self.tk.ma_dung = f"lỗi mạng: {type(e).__name__}", LOI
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


def tao_bang_phien(con: sqlite3.Connection) -> None:
    con.execute(
        "CREATE TABLE IF NOT EXISTS phien (bat_dau TEXT, ket_thuc TEXT, so_request INTEGER,"
        " so_trang INTEGER, so_trang_doi INTEGER, so_byte INTEGER, ly_do_dung TEXT, ma_dung TEXT)"
    )
    cot = {r[1] for r in con.execute("PRAGMA table_info(phien)")}
    if "ma_dung" not in cot:  # file trạng thái tạo trước khi có cột này
        con.execute("ALTER TABLE phien ADD COLUMN ma_dung TEXT")


def dem_crawl(luc: datetime) -> date:
    """Đêm crawl theo giờ Việt Nam: 22:00 ngày D tới 06:00 ngày D+1 đều thuộc đêm D.

    Lấy mốc giữa trưa để một lần thử ban ngày với --ngoai-gio cũng thuộc đúng một đêm.
    """
    luc = luc.astimezone(VN)
    return (luc - timedelta(days=1)).date() if luc.hour < 12 else luc.date()


def lan_dung_gan_nhat(
    con: sqlite3.Connection, bay_gio: datetime | None = None
) -> tuple[str, str] | None:
    """Lần dừng theo quy tắc 6 trong đêm crawl hiện tại, nếu có: khi đó không chạy lại."""
    tao_bang_phien(con)
    dem = dem_crawl(bay_gio or datetime.now(VN))
    dau_hoi = ",".join("?" * len(MA_KHONG_CHAY_LAI))
    rows = con.execute(
        f"SELECT bat_dau, ly_do_dung FROM phien WHERE ma_dung IN ({dau_hoi}) ORDER BY bat_dau DESC",
        MA_KHONG_CHAY_LAI,
    ).fetchall()
    for bat_dau, ly_do in rows:
        if dem_crawl(datetime.fromisoformat(bat_dau)) == dem:
            return bat_dau, ly_do
    return None


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawTextHelpFormatter)
    ap.add_argument("--toi-da", type=int, default=5, help="số trang văn bản tối đa (mặc định 5)")
    ap.add_argument("--sitemap", type=int, nargs="*", help="chỉ tải các sitemap này (1–12)")
    ap.add_argument("--bo-qua-sitemap", action="store_true", help="dùng hàng đợi đã có")
    ap.add_argument("--ngoai-gio", action="store_true", help="cho phép chạy ngoài 22:00–06:00")
    ap.add_argument("--db", type=Path, default=ROOT / "data" / "crawl" / "vbpl_state.db")
    ap.add_argument("--thu-muc", type=Path, default=ROOT / "data" / "crawl" / "vbpl")
    a = ap.parse_args(argv)

    _doc_env()
    cfg = CauHinh(
        lien_he=os.environ.get("CRAWL_CONTACT", ""),
        db=a.db,
        thu_muc=a.thu_muc,
        toi_da=a.toi_da,
        ngoai_gio=a.ngoai_gio,
    )
    con = dc.mo(cfg.db)
    chan = lan_dung_gan_nhat(con)
    con.close()
    if chan:
        print(f"Đêm nay đã bị dừng lúc {chan[0]}: {chan[1]}. Không chạy lại trong đêm này.")
        return 1

    tk = Crawler(cfg).chay(bo_qua_sitemap=a.bo_qua_sitemap, chi_sitemap=a.sitemap)
    print(
        f"\nRequest {tk.request} | trang {tk.trang} | đổi {tk.trang_doi} | lỗi tách {tk.loi_tach}"
        f" | 404 {tk.khong_tim_thay} | {tk.byte / 1e6:.1f} MB | dừng vì: {tk.ly_do_dung}"
    )
    if tk.ma_dung == CHAN:
        print("Bị chặn: không thử cách nào khác để qua, báo chủ dự án (CLAUDE.md mục 4.2).")
    return 0 if tk.ma_dung == XONG else 1


def _doc_env(path: Path = ROOT / ".env") -> None:
    if not path.exists():
        return
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            k, v = line.split("=", 1)
            os.environ.setdefault(k.strip(), v.strip().strip('"').strip("'"))


if __name__ == "__main__":
    sys.exit(main())
