"""Lệnh crawl vbpl.vn. Chỉ chạy tay trên laptop, không chạy theo lịch, không chạy trong CI.

Lệnh gửi request (cần CRAWL_CONTACT trong .env, chỉ chạy trong 22:00–06:00 giờ Việt Nam):
  python -m crawl sitemap [--chi 1 2 ...]      # make crawl-sitemap: robots + 12 sitemap + da-co
  python -m crawl crawl [--toi-da N]           # make crawl: robots + tải theo hàng đợi
  Thêm --ngoai-gio để thử ngoài khung giờ (tối đa 20 trang).

Lệnh offline (không gửi request):
  python -m crawl thong-ke                     # make crawl-thong-ke
  python -m crawl da-co                        # đánh dấu văn bản đã có trong legal.db
  python -m crawl ghep-noi [--markdown]        # đo ghép nối id vbpl.vn = ItemID pháp điển
  python -m crawl ke-hoach [--gioi-han N]      # hàng đợi, có lý do
  python -m crawl nap-trang ID FILE.html[.gz]  # nạp một trang đã lưu, in chênh lệch
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path
from typing import Any

from crawl import doi_chieu_vbpl as dc
from crawl import fetch, ghep_noi

ROOT = Path(__file__).resolve().parent.parent
LEGAL_DB = ROOT / "data" / "legal.db"


def _in(x: Any) -> None:
    print(json.dumps(x, ensure_ascii=False, indent=1))


def _da_co(con: Any, legal_db: Path) -> dict[str, int] | None:
    """Đánh dấu văn bản đã có, nếu có legal.db. ItemID lấy từ parquet pháp điển nếu đã tải."""
    if not legal_db.exists():
        print(f"Không có {legal_db}: bỏ qua bước đánh dấu văn bản đã có.")
        return None
    try:
        item_ids = set(ghep_noi.doc_item_id(ghep_noi.thu_muc_phap_dien()))
    except (FileNotFoundError, KeyError):
        item_ids = set()
    if not item_ids:
        print("Chưa có parquet pháp điển (make ingest): chỉ khớp theo số hiệu.")
    return dc.danh_dau_da_co(con, dc.so_hieu_legal(legal_db), item_ids)


def _phien(a: argparse.Namespace, sitemap: bool, trang: bool) -> int:
    fetch.doc_env()
    cfg = fetch.CauHinh(
        lien_he=os.environ.get("CRAWL_CONTACT", ""),
        db=a.db,
        thu_muc=a.thu_muc,
        toi_da=a.toi_da if trang else 0,
        ngoai_gio=a.ngoai_gio,
    )
    con = dc.mo(cfg.db)
    chan = fetch.lan_dung_gan_nhat(con)
    con.close()
    if chan:
        print(f"Đêm nay đã bị dừng lúc {chan[0]}: {chan[1]}. Không chạy lại trong đêm này.")
        return 1

    tk = fetch.Crawler(cfg).chay(sitemap=sitemap, trang=trang, chi_sitemap=a.chi)
    if tk.sitemap:
        s = tk.sitemap
        print(
            f"Sitemap {s['file']} file, {s['url']} URL: mới {s['moi']} | lastmod đổi {s['doi']}"
            f" | không đổi {s['giu']} | biến mất {s['bien_mat']}"
        )
        if sitemap and tk.ma_dung == fetch.XONG:
            con = dc.mo(cfg.db)
            kq = _da_co(con, a.legal_db)
            if kq:
                print(f"Đã có trong legal.db: {kq}")
            print(f"Hàng đợi: {dc.thong_ke(con)['can_tai']}")
            con.close()
    if trang:
        print(
            f"Request {tk.request} | trang {tk.trang} | đổi {tk.trang_doi}"
            f" | lỗi tách {tk.loi_tach} | 404 {tk.khong_tim_thay} | {tk.byte / 1e6:.1f} MB"
        )
        if tk.id_loi_tach:
            print(f"Lỗi tách: {', '.join(tk.id_loi_tach)}")
    print(f"Dừng vì: {tk.ly_do_dung} ({tk.ma_dung})")
    if tk.ma_dung == fetch.CHAN:
        print("Bị chặn: không thử cách nào khác để qua, báo chủ dự án (CLAUDE.md mục 4.2).")
    elif tk.ma_dung in fetch.MA_MANG:
        print(
            "Không kết nối được tới vbpl.vn. Mở https://vbpl.vn bằng trình duyệt trên cùng máy:"
            " không vào được thì là mạng hoặc máy chủ, thử lại sau; vào được thì có thể máy chủ"
            " đang chặn crawler, dừng và báo chủ dự án. Không đổi IP, không dùng proxy."
            f" Dừng vì mạng {fetch.SO_LAN_MANG_TOI_DA} lần trong một đêm thì khóa tới đêm sau."
        )
    # Hết khung giờ giữa chừng là kết thúc bình thường của một đêm (make cap-nhat vẫn build tiếp).
    xong = tk.ma_dung == fetch.XONG or (tk.ma_dung == fetch.NGOAI_GIO and tk.request > 0)
    return 0 if xong else 1


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(
        prog="python -m crawl", description=__doc__, formatter_class=argparse.RawTextHelpFormatter
    )
    ap.add_argument("--db", type=Path, default=dc.DB_MAC_DINH)
    ap.add_argument("--thu-muc", type=Path, default=ROOT / "data" / "crawl" / "vbpl")
    ap.add_argument("--legal-db", type=Path, default=LEGAL_DB)
    sub = ap.add_subparsers(dest="lenh", required=True)

    s = sub.add_parser("sitemap", help="robots.txt + sitemap trung ương + da-co")
    s.add_argument("--chi", type=int, nargs="+", help="chỉ tải các sitemap này (1–12)")
    s.add_argument("--ngoai-gio", action="store_true", help="thử ngoài 22:00–06:00")
    c = sub.add_parser("crawl", help="robots.txt + tải trang theo hàng đợi")
    c.add_argument("--toi-da", type=int, default=2000, help="số trang tối đa (mặc định 2000)")
    c.add_argument("--ngoai-gio", action="store_true", help="thử ngoài 22:00–06:00, tối đa 20")
    sub.add_parser("thong-ke", help="đã tải, còn chờ, thay đổi gần đây, các phiên")
    sub.add_parser("da-co", help="đánh dấu văn bản đã có trong legal.db")
    g = sub.add_parser("ghep-noi", help="đo tỷ lệ id vbpl.vn trùng ItemID pháp điển")
    g.add_argument("--markdown", action="store_true", help="in bảng để dán vào PR")
    k = sub.add_parser("ke-hoach", help="hàng đợi tải")
    k.add_argument("--gioi-han", type=int)
    n = sub.add_parser("nap-trang", help="nạp một trang đã lưu")
    n.add_argument("id")
    n.add_argument("file", type=Path)
    a = ap.parse_args(argv)

    if a.lenh == "sitemap":
        a.toi_da = 0
        return _phien(a, sitemap=True, trang=False)
    if a.lenh == "crawl":
        a.chi = None
        return _phien(a, sitemap=False, trang=True)

    con = dc.mo(a.db)
    try:
        if a.lenh == "thong-ke":
            _in(dc.thong_ke(con))
        elif a.lenh == "da-co":
            kq = _da_co(con, a.legal_db)
            if kq is None:
                return 1
            _in(kq)
        elif a.lenh == "ghep-noi":
            bc = ghep_noi.bao_cao(con, ghep_noi.doc_item_id(ghep_noi.thu_muc_phap_dien()))
            print(ghep_noi.bang_markdown(bc) if a.markdown else json.dumps(bc, ensure_ascii=False))
        elif a.lenh == "ke-hoach":
            for url, ly_do in dc.ke_hoach(con, a.gioi_han):
                print(f"{ly_do:42} {url}")
        else:
            _in(dc.nap_trang(con, a.id, a.file))
    finally:
        con.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
