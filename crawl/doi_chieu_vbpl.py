"""Trạng thái crawl vbpl.vn và đối chiếu, để chỉ tải và xử lý lại phần thật sự đổi.

Hai tầng, từ rẻ đến đắt:
  1. Sitemap: so danh sách URL và lastmod với lần trước -> mới / lastmod đổi / không đổi / biến mất.
     Chỉ "mới" và "lastmod đổi" được đưa vào hàng đợi tải.
  2. Nội dung: băm metadata (bỏ các trường do bộ lập lịch tự đổi) và băm từng điều, khoản, điểm
     theo UUID; UUID bị cấp lại gần hết thì so theo cấp và nhãn. Kết quả: đơn vị nào thêm, bớt, sửa.

vbpl.vn không trả ETag hay Last-Modified, nên không có tầng tải có điều kiện (khảo sát
01–02/12/2026). Trạng thái lưu trong data/crawl/vbpl_state.db. Module này không gửi request nào:
tải trang là việc của crawl/fetch.py, tách trang là việc của crawl/parse.py.
"""

from __future__ import annotations

import hashlib
import json
import re
import sqlite3
import unicodedata
from collections import Counter
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from crawl.parse import (
    TRUONG_BO_QUA,
    TRUONG_META,
    DonVi,
    chuan_hoa_text,
    doc_file,
    tach_trang,
)

DB_MAC_DINH = Path(__file__).resolve().parent.parent / "data" / "crawl" / "vbpl_state.db"

# Cột etag, last_modified của bảng trang không còn dùng (vbpl.vn không trả hai header này); giữ lại
# để file trạng thái tạo từ trước vẫn mở được.
SCHEMA = """
CREATE TABLE IF NOT EXISTS url (
  id TEXT PRIMARY KEY, url TEXT NOT NULL, loai TEXT, so_hieu_slug TEXT,
  lastmod TEXT, lastmod_truoc TEXT, lan_dau_thay TEXT, lan_cuoi_thay TEXT,
  bien_mat INTEGER DEFAULT 0, da_co_trong_legal INTEGER DEFAULT 0, khop_theo TEXT
);
CREATE TABLE IF NOT EXISTS trang (
  id TEXT PRIMARY KEY, tai_luc TEXT, lastmod_khi_tai TEXT, etag TEXT, last_modified TEXT,
  meta_hash TEXT, noi_dung_hash TEXT, so_hieu TEXT, eff_status TEXT, eff_to TEXT, so_don_vi INTEGER
);
CREATE TABLE IF NOT EXISTS don_vi (
  id_vb TEXT, uuid TEXT, thu_tu INTEGER, cap TEXT, nhan TEXT, text_hash TEXT,
  PRIMARY KEY (id_vb, uuid)
);
CREATE TABLE IF NOT EXISTS thay_doi (
  id_vb TEXT, luc TEXT, loai TEXT, chi_tiet TEXT
);
CREATE TABLE IF NOT EXISTS phien (
  bat_dau TEXT, ket_thuc TEXT, so_request INTEGER, so_trang INTEGER, so_trang_doi INTEGER,
  so_byte INTEGER, ly_do_dung TEXT, ma_dung TEXT
);
CREATE INDEX IF NOT EXISTS ix_url_slug ON url(so_hieu_slug);
CREATE INDEX IF NOT EXISTS ix_thay_doi_luc ON thay_doi(luc);
"""
# Cột thêm sau khi đã có file trạng thái: (bảng, cột, kiểu).
COT_THEM = (("url", "khop_theo", "TEXT"), ("phien", "ma_dung", "TEXT"))


def bay_gio() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def mo(db: str | Path) -> sqlite3.Connection:
    Path(db).parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(db)
    con.executescript(SCHEMA)
    for bang, cot, kieu in COT_THEM:
        if cot not in {r[1] for r in con.execute(f"PRAGMA table_info({bang})")}:
            con.execute(f"ALTER TABLE {bang} ADD COLUMN {cot} {kieu}")
    return con


def bam(s: str) -> str:
    return hashlib.sha256(s.encode("utf-8")).hexdigest()[:20]


# ---------- Tầng 1: sitemap ----------

LOAI = (
    "van-ban-hop-nhat",
    "thong-tu-lien-tich",
    "thong-tu",
    "nghi-dinh",
    "nghi-quyet-lien-tich",
    "nghi-quyet",
    "quyet-dinh",
    "bo-luat",
    "luat",
    "phap-lenh",
    "lenh",
    "chi-thi",
    "hien-phap",
)


def tach_url(url: str) -> tuple[str, str, str | None]:
    """(id, loại, số hiệu đoán từ slug). Id là số, UUID, hoặc có hậu tố như hhtquyetdinh_123."""
    slug = url.strip().split("/chi-tiet/", 1)[-1]
    vb_id = slug.rsplit("--", 1)[-1]
    loai = next((k for k in LOAI if slug.startswith(k)), "khac")
    # "nghi-dinh-so-112-2017-nd-cp-quy-dinh-..." -> 8 token đầu sau "so-". Không đoán chỗ kết thúc
    # số hiệu ở đây: khi đối chiếu sẽ thử các tiền tố với tập số hiệu đã biết.
    m = re.search(r"(?:^|-)so-(\d[0-9a-z-]*)", slug)
    return vb_id, loai, ("-".join(m.group(1).split("-")[:8]) if m else None)


def nap_sitemap(con: sqlite3.Connection, files: list[str], day_du: bool = False) -> dict[str, int]:
    """Nạp các file sitemap đã tải, chia URL thành mới / lastmod đổi / không đổi / biến mất.

    Chỉ đánh dấu biến mất khi `day_du` (đã nạp đủ 12 file trung ương của lần này): nạp một phần thì
    URL vắng mặt có thể nằm ở file khác.
    """
    luc = bay_gio()
    thay: dict[str, tuple[str, str]] = {}
    for f in files:
        t = doc_file(f)
        for loc, lastmod in re.findall(r"<loc>(.*?)</loc>\s*<lastmod>(.*?)</lastmod>", t, re.S):
            thay[tach_url(loc)[0]] = (loc.strip(), lastmod.strip()[:10])
    cu = {r[0]: r[1] for r in con.execute("SELECT id, lastmod FROM url WHERE bien_mat = 0")}
    moi = doi = giu = 0
    for vb_id, (loc, lastmod) in thay.items():
        _, loai, so = tach_url(loc)
        if vb_id not in cu:
            moi += 1
            con.execute(
                "INSERT INTO url(id, url, loai, so_hieu_slug, lastmod, lan_dau_thay,"
                " lan_cuoi_thay, bien_mat) VALUES(?,?,?,?,?,?,?,0)"
                " ON CONFLICT(id) DO UPDATE SET url=excluded.url,"
                " lastmod=excluded.lastmod, lan_cuoi_thay=excluded.lan_cuoi_thay, bien_mat=0",
                (vb_id, loc, loai, so, lastmod, luc, luc),
            )
        elif cu[vb_id] != lastmod:
            doi += 1
            con.execute(
                "UPDATE url SET lastmod_truoc=lastmod, lastmod=?, url=?, lan_cuoi_thay=?"
                " WHERE id=?",
                (lastmod, loc, luc, vb_id),
            )
        else:
            giu += 1
            con.execute("UPDATE url SET lan_cuoi_thay=? WHERE id=?", (luc, vb_id))
    mat = [i for i in cu if i not in thay] if day_du else []
    con.executemany("UPDATE url SET bien_mat=1 WHERE id=?", [(i,) for i in mat])
    con.executemany(
        "INSERT INTO thay_doi VALUES(?,?,?,?)",
        [(i, luc, "bien_mat_khoi_sitemap", "{}") for i in mat],
    )
    con.commit()
    return {"url": len(thay), "moi": moi, "doi": doi, "giu": giu, "bien_mat": len(mat)}


LY_DO = {
    0: "đã có trong legal.db, chưa có trạng thái",
    1: "văn bản hợp nhất mới",
    2: "lastmod đổi",
    3: "văn bản mới",
}


def ke_hoach(con: sqlite3.Connection, gioi_han: int | None) -> list[tuple[str, str]]:
    """Văn bản cần tải: chưa từng tải, hoặc lastmod sitemap mới hơn lastmod lúc tải.

    Thứ tự ưu tiên: đã có trong legal.db mà chưa tải (khớp theo ItemID pháp điển trước), văn bản
    hợp nhất mới, đã tải mà lastmod đổi, văn bản mới khác.
    """
    rows = con.execute(
        """SELECT u.id, u.url, u.loai, u.da_co_trong_legal, t.id IS NULL AS chua_tai, u.khop_theo
           FROM url u LEFT JOIN trang t ON t.id = u.id
           WHERE u.bien_mat = 0
             AND (t.id IS NULL OR u.lastmod > COALESCE(t.lastmod_khi_tai, ''))"""
    ).fetchall()

    def uu_tien(r: tuple[Any, ...]) -> int:
        _, _, loai, da_co, chua_tai, _ = r
        if da_co and chua_tai:
            return 0
        if loai == "van-ban-hop-nhat" and chua_tai:
            return 1
        if not chua_tai:
            return 2
        return 3

    rows.sort(key=lambda r: (uu_tien(r), r[5] != "item_id", r[0]))
    rows = rows if gioi_han is None else rows[: max(gioi_han, 0)]
    return [(r[1], LY_DO[uu_tien(r)]) for r in rows]


# ---------- Tầng 2: nội dung ----------


def meta_hash(doc: dict[str, Any]) -> str:
    m = {k: doc.get(k) for k in TRUONG_META if k not in TRUONG_BO_QUA}
    return bam(json.dumps(m, ensure_ascii=False, sort_keys=True))


def nap_trang(con: sqlite3.Connection, vb_id: str, file: str | Path) -> dict[str, Any]:
    """Tách rồi nạp một trang đã lưu. Xem `nap_trang_da_tach`."""
    doc, dv, noi_dung = tach_trang(doc_file(file))
    return nap_trang_da_tach(con, vb_id, doc, dv, noi_dung)


def nap_trang_da_tach(
    con: sqlite3.Connection, vb_id: str, doc: dict[str, Any], dv: list[DonVi], noi_dung: str
) -> dict[str, Any]:
    """So mã băm với lần tải trước: `lan_dau`, `khong_doi` hoặc `co_doi`, rồi ghi trạng thái mới.

    Id trong trang khác id trên URL thì ValueError (không ghi gì).
    """
    if str(doc.get("id")) != vb_id:
        raise ValueError(f"id trong trang ({doc.get('id')}) khác id yêu cầu ({vb_id})")
    mh = meta_hash(doc)
    nh = bam(chuan_hoa_text(noi_dung))
    luc = bay_gio()
    lastmod = (con.execute("SELECT lastmod FROM url WHERE id=?", (vb_id,)).fetchone() or [None])[0]
    cu = con.execute(
        "SELECT meta_hash, noi_dung_hash, eff_status FROM trang WHERE id=?", (vb_id,)
    ).fetchone()
    eff = (doc.get("effStatus") or {}).get("code")
    kq: dict[str, Any] = {
        "id": vb_id,
        "so_hieu": doc.get("docNum"),
        "eff_status": eff,
        "so_don_vi": len(dv),
    }
    if cu is None:
        kq["loai"] = "lan_dau"
    else:
        kq["meta_doi"] = cu[0] != mh
        kq["noi_dung_doi"] = cu[1] != nh
        if cu[2] != eff:
            kq["eff_status"] = f"{cu[2]} -> {eff}"
        kq["loai"] = "co_doi" if kq["meta_doi"] or kq["noi_dung_doi"] else "khong_doi"
        if kq["noi_dung_doi"]:
            kq.update(so_sanh_don_vi(con, vb_id, dv))

    con.execute(
        "INSERT INTO trang VALUES(?,?,?,NULL,NULL,?,?,?,?,?,?) ON CONFLICT(id) DO UPDATE SET"
        " tai_luc=excluded.tai_luc, lastmod_khi_tai=excluded.lastmod_khi_tai,"
        " meta_hash=excluded.meta_hash, noi_dung_hash=excluded.noi_dung_hash,"
        " so_hieu=excluded.so_hieu, eff_status=excluded.eff_status, eff_to=excluded.eff_to,"
        " so_don_vi=excluded.so_don_vi",
        (vb_id, luc, lastmod, mh, nh, doc.get("docNum"), eff, doc.get("effTo"), len(dv)),
    )
    con.execute("DELETE FROM don_vi WHERE id_vb=?", (vb_id,))
    con.executemany(
        "INSERT INTO don_vi VALUES(?,?,?,?,?,?)",
        [(vb_id, d.uuid, d.thu_tu, d.cap, d.nhan, bam(d.text)) for d in dv],
    )
    if kq["loai"] != "khong_doi":
        con.execute(
            "INSERT INTO thay_doi VALUES(?,?,?,?)",
            (vb_id, luc, kq["loai"], json.dumps(kq, ensure_ascii=False)),
        )
    con.commit()
    return kq


def _theo_nhan(ds: list[tuple[str, str, Any]]) -> dict[tuple[str, str, int], Any]:
    """Khóa (cấp, nhãn, lần xuất hiện thứ mấy của cặp đó) -> giá trị; danh sách theo thứ tự."""
    dem: Counter[tuple[str, str]] = Counter()
    out = {}
    for cap, nhan, v in ds:
        out[(cap, nhan, dem[(cap, nhan)])] = v
        dem[(cap, nhan)] += 1
    return out


def so_sanh_don_vi(con: sqlite3.Connection, vb_id: str, moi: list[DonVi]) -> dict[str, Any]:
    """Đơn vị thêm, bớt, sửa so với lần tải trước.

    So theo UUID. Khi văn bản được nhập lại, vbpl.vn có thể cấp UUID mới cho gần hết đơn vị: khi đó
    so theo (cấp, nhãn), để không báo hàng trăm đơn vị đổi.
    """
    rows = con.execute(
        "SELECT uuid, text_hash, cap, nhan FROM don_vi WHERE id_vb=? ORDER BY thu_tu", (vb_id,)
    ).fetchall()
    cu = {r[0]: (r[1], r[2], r[3]) for r in rows}
    moi_map = {d.uuid: d for d in moi}
    chung = cu.keys() & moi_map.keys()
    kq: dict[str, Any] = {}
    if cu and len(chung) < 0.5 * min(len(cu), len(moi_map)):
        kq = {"so_theo": "nhan", "uuid_chung": len(chung)}
        cu_k = _theo_nhan([(c, n, h) for _, h, c, n in rows])
        moi_k = _theo_nhan([(d.cap, d.nhan, d) for d in moi])
        them = [moi_k[k] for k in moi_k.keys() - cu_k.keys()]
        bot = [k[1] for k in cu_k.keys() - moi_k.keys()]
        sua = [moi_k[k] for k in cu_k.keys() & moi_k.keys() if cu_k[k] != bam(moi_k[k].text)]
    else:
        them = [moi_map[u] for u in moi_map.keys() - cu.keys()]
        bot = [cu[u][2] for u in cu.keys() - moi_map.keys()]
        sua = [moi_map[u] for u in chung if cu[u][0] != bam(moi_map[u].text)]
    them.sort(key=lambda d: d.thu_tu)
    sua.sort(key=lambda d: d.thu_tu)
    return kq | {
        "them": [d.nhan for d in them][:20],
        "bot": sorted(bot)[:20],
        "sua": [d.nhan for d in sua][:20],
        "so_them": len(them),
        "so_bot": len(bot),
        "so_sua": len(sua),
    }


# ---------- Đối chiếu với legal.db hiện có ----------


def chuan_so_hieu(s: str) -> str:
    s = unicodedata.normalize("NFD", s.lower()).replace("đ", "d")
    s = "".join(c for c in s if unicodedata.category(c) != "Mn")
    return re.sub(r"[^0-9a-z]+", "-", s).strip("-")


def khop_tien_to(so_hieu_slug: str, da_biet: set[str]) -> bool:
    """Một tiền tố (tối thiểu 3 token: số-năm-loại) của số hiệu trong slug có trong tập đã biết."""
    t = so_hieu_slug.split("-")
    return any("-".join(t[:k]) in da_biet for k in range(len(t), 2, -1))


def so_hieu_legal(legal_db: str | Path, bang: str = "documents", cot: str = "so_hieu") -> set[str]:
    lg = sqlite3.connect(f"file:{legal_db}?mode=ro", uri=True)
    try:
        sql = f"SELECT {cot} FROM {bang} WHERE {cot} IS NOT NULL"
        return {chuan_so_hieu(r[0]) for r in lg.execute(sql)}
    finally:
        lg.close()


def danh_dau_da_co(
    con: sqlite3.Connection, so_hieu: set[str], item_ids: set[str] | None = None
) -> dict[str, int]:
    """Đánh dấu URL của văn bản đã có trong legal.db (nhóm ưu tiên 1 của `ke_hoach`).

    Mỗi URL khớp theo cách chắc nhất có được:
      1. `item_id`: id trên vbpl.vn trùng ItemID mà ghi chú nguồn của pháp điển trỏ tới;
      2. `doc_num`: trang đã tải, docNum (số hiệu chính xác) có trong legal.db;
      3. `slug`: chưa tải, tiền tố số hiệu đoán từ slug (tối thiểu 3 token) có trong legal.db.
    """
    item_ids = item_ids or set()
    rows = con.execute(
        "SELECT u.id, u.so_hieu_slug, t.so_hieu FROM url u LEFT JOIN trang t ON t.id = u.id"
    ).fetchall()
    khop: dict[str, str] = {}
    for vb_id, slug, doc_num in rows:
        if vb_id in item_ids:
            khop[vb_id] = "item_id"
        elif doc_num:
            if chuan_so_hieu(doc_num) in so_hieu:
                khop[vb_id] = "doc_num"
        elif slug and khop_tien_to(slug, so_hieu):
            khop[vb_id] = "slug"
    con.execute("UPDATE url SET da_co_trong_legal=0, khop_theo=NULL")
    con.executemany(
        "UPDATE url SET da_co_trong_legal=1, khop_theo=? WHERE id=?",
        [(cach, i) for i, cach in khop.items()],
    )
    con.commit()
    return {"url": len(rows), "khop": len(khop)} | dict(Counter(khop.values()))


def thong_ke(con: sqlite3.Connection, so_phien: int = 5, so_doi: int = 10) -> dict[str, Any]:
    def q(sql: str) -> Any:
        return con.execute(sql).fetchone()[0]

    doi = con.execute(
        "SELECT id_vb, luc, chi_tiet FROM thay_doi WHERE loai='co_doi' ORDER BY luc DESC LIMIT ?",
        (so_doi,),
    ).fetchall()
    phien = con.execute(
        "SELECT bat_dau, ket_thuc, so_request, so_trang, so_trang_doi, so_byte, ma_dung,"
        " ly_do_dung FROM phien ORDER BY bat_dau DESC LIMIT ?",
        (so_phien,),
    ).fetchall()
    ten_phien = ("bat_dau", "ket_thuc", "request", "trang", "doi", "byte", "ma_dung", "ly_do")
    return {
        "url_dang_co": q("SELECT count(*) FROM url WHERE bien_mat=0"),
        "bien_mat": q("SELECT count(*) FROM url WHERE bien_mat=1"),
        "da_tai": q("SELECT count(*) FROM trang"),
        "khop_legal": dict(
            con.execute(
                "SELECT COALESCE(khop_theo, '?'), count(*) FROM url"
                " WHERE da_co_trong_legal=1 GROUP BY 1"
            )
        ),
        "can_tai": dict(Counter(ly for _, ly in ke_hoach(con, None))),
        "eff_status": dict(con.execute("SELECT eff_status, count(*) FROM trang GROUP BY 1")),
        "thay_doi": dict(con.execute("SELECT loai, count(*) FROM thay_doi GROUP BY loai")),
        "doi_gan_day": [
            {"id": i, "luc": luc}
            | {
                k: v
                for k, v in json.loads(ct).items()
                if k in ("so_hieu", "eff_status", "sua", "them", "bot", "so_theo")
            }
            for i, luc, ct in doi
        ],
        "phien": [dict(zip(ten_phien, r, strict=True)) for r in phien],
    }
