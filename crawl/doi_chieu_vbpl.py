"""Đối chiếu dữ liệu vbpl.vn đã có với dữ liệu mới, để chỉ tải và xử lý lại phần thật sự đổi.

Hai tầng, từ rẻ đến đắt:
  1. Sitemap: so danh sách URL và lastmod với lần trước -> mới / lastmod đổi / không đổi / biến mất.
     Chỉ "mới" và "lastmod đổi" được đưa vào hàng đợi tải.
  2. Nội dung: băm metadata (bỏ các trường do bộ lập lịch tự đổi) và băm từng điều, khoản, điểm
     theo UUID. So với lần trước -> biết chính xác đơn vị nào thêm, bớt, sửa.

vbpl.vn không trả ETag hay Last-Modified, nên không có tầng tải có điều kiện (khảo sát
01–02/12/2026).
Trạng thái lưu trong một file SQLite (mặc định data/crawl/vbpl_state.db). Module này không gửi
request nào; tải trang là việc của crawl/vi_du_crawl.py.

Lệnh:
  python -m crawl.doi_chieu_vbpl sitemap FILE.xml[.gz] ... [--day-du]  # nạp sitemap đã tải
  python -m crawl.doi_chieu_vbpl ke-hoach [--gioi-han N]               # id cần tải, có lý do
  python -m crawl.doi_chieu_vbpl nap-trang ID FILE.html[.gz]           # nạp trang, in chênh lệch
  python -m crawl.doi_chieu_vbpl da-co LEGAL_DB                        # đánh dấu văn bản đã có
  python -m crawl.doi_chieu_vbpl thong-ke
"""

from __future__ import annotations

import argparse
import gzip
import hashlib
import html as H
import json
import re
import sqlite3
import sys
import unicodedata
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

DB_MAC_DINH = "data/crawl/vbpl_state.db"

# Các trường initialDoc do bộ lập lịch của vbpl.vn tự cập nhật hằng ngày: không đưa vào mã băm.
TRUONG_BO_QUA = {
    "updatedBy",
    "updatedDate",
    "publicDate",
    "viewCount",
    "showViewCount",
    "documentContent",
}
TRUONG_META = (
    "docNum",
    "title",
    "docType",
    "docGroup",
    "issueDate",
    "effFrom",
    "effTo",
    "effStatus",
    "organization",
    "documentIssues",
    "documentMajors",
    "documentFields",
    "isConsolidatedDocument",
    "isEffectAllDocument",
    "applicationNote",
    "status",
)

# Cột etag, last_modified của bảng trang không còn dùng (vbpl.vn không trả hai header này); giữ lại
# để file trạng thái tạo từ trước vẫn mở được.
SCHEMA = """
CREATE TABLE IF NOT EXISTS url (
  id TEXT PRIMARY KEY, url TEXT NOT NULL, loai TEXT, so_hieu_slug TEXT,
  lastmod TEXT, lastmod_truoc TEXT, lan_dau_thay TEXT, lan_cuoi_thay TEXT,
  bien_mat INTEGER DEFAULT 0, da_co_trong_legal INTEGER DEFAULT 0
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
CREATE INDEX IF NOT EXISTS ix_url_slug ON url(so_hieu_slug);
"""


def bay_gio() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def mo(db: str | Path) -> sqlite3.Connection:
    Path(db).parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(db)
    con.executescript(SCHEMA)
    return con


def bam(s: str) -> str:
    return hashlib.sha256(s.encode("utf-8")).hexdigest()[:20]


def doc_file(path: str | Path) -> str:
    """Đọc file đã lưu: crawler lưu dạng .gz, file khảo sát cũ là text thường."""
    p = Path(path)
    data = p.read_bytes()
    if p.suffix == ".gz" or data[:2] == b"\x1f\x8b":
        data = gzip.decompress(data)
    return data.decode("utf-8")


def chuan_hoa_text(s: str) -> str:
    s = H.unescape(re.sub(r"<[^>]+>", " ", s))
    s = unicodedata.normalize("NFC", s).replace("\xa0", " ")
    return re.sub(r"\s+", " ", s).strip()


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

    Thứ tự ưu tiên: đã có trong legal.db mà chưa tải, văn bản hợp nhất mới, đã tải mà lastmod đổi,
    văn bản mới khác.
    """
    rows = con.execute(
        """SELECT u.id, u.url, u.loai, u.da_co_trong_legal, t.id IS NULL AS chua_tai
           FROM url u LEFT JOIN trang t ON t.id = u.id
           WHERE u.bien_mat = 0
             AND (t.id IS NULL OR u.lastmod > COALESCE(t.lastmod_khi_tai, ''))"""
    ).fetchall()

    def uu_tien(r: tuple[Any, ...]) -> int:
        _, _, loai, da_co, chua_tai = r
        if da_co and chua_tai:
            return 0
        if loai == "van-ban-hop-nhat" and chua_tai:
            return 1
        if not chua_tai:
            return 2
        return 3

    rows.sort(key=lambda r: (uu_tien(r), r[0]))
    return [(r[1], LY_DO[uu_tien(r)]) for r in rows[: gioi_han or len(rows)]]


# ---------- Tầng 2: nội dung ----------


@dataclass
class DonVi:
    uuid: str
    thu_tu: int
    cap: str
    nhan: str
    text: str


def rsc_bytes(raw: str) -> bytes:
    """Ghép các chuỗi `self.__next_f.push([1,"…"])` (payload RSC của Next.js) thành bytes UTF-8."""
    parts = [
        json.loads(f'"{s}"')
        for s in re.findall(r'self\.__next_f\.push\(\[1,"(.*?)"\]\)</script>', raw, flags=re.S)
    ]
    return "".join(parts).encode("utf-8")


def tach_trang(raw: str) -> tuple[dict[str, Any], list[DonVi], str]:
    """(initialDoc, các đơn vị, HTML toàn văn). Không có initialDoc thì ValueError."""
    b = rsc_bytes(raw)
    i = b.find(b'"initialDoc":')
    if i < 0:
        raise ValueError("không thấy initialDoc (trang lỗi, bị chặn hoặc đổi cấu trúc)")
    doc, _ = json.JSONDecoder().raw_decode(b[i + len(b'"initialDoc":') :].decode("utf-8"))
    ref = (doc.get("documentContent") or {}).get("content") or ""
    noi_dung = ""
    if isinstance(ref, str) and ref.startswith("$"):
        m = re.search(rb"(?:^|\n)" + re.escape(ref[1:].encode()) + rb":T([0-9a-f]+),", b)
        if m:
            n = int(m.group(1), 16)  # độ dài khối T tính theo byte UTF-8, không theo ký tự
            noi_dung = b[m.end() : m.end() + n].decode("utf-8", errors="replace")
    elif isinstance(ref, str):
        noi_dung = ref
    return doc, tach_don_vi(noi_dung), noi_dung


CAP = {
    "prov-chapter": "chuong",
    "prov-article": "dieu",
    "prov-clause": "khoan",
    "prov-item": "diem",
    "prov-content": "noi_dung",
}
_SO = re.compile(r"(Chương [IVXLC]+|Điều \d+[a-zđ]?|\d+[a-zđ]?(?=\.)|[a-zđ](?=\)))")


def tach_don_vi(noi_dung: str) -> list[DonVi]:
    """Các đoạn `prov-*` thành đơn vị chương, điều, khoản, điểm, nội dung, kèm nhãn đầy đủ.

    `parent-id` chỉ có ở khoảng một nửa số đoạn, nên cấp bậc dựng theo thứ tự đoạn. Đoạn không có
    id, hoặc trùng id với đoạn trước (tiêu đề chương hai dòng), được gộp vào đơn vị trước.
    """
    out: list[DonVi] = []
    vt: dict[str, str] = {}
    pat = r'<(p|div)\s([^>]*class="prov-[^"]+"[^>]*)>(.*?)</\1>'
    for _tag, attrs, inner in re.findall(pat, noi_dung, re.S):
        cls = re.search(r'class="(prov-[\w-]+)', attrs).group(1)
        m_id = re.search(r'(?<![\w-])id="([^"]+)"', attrs)
        uid = m_id.group(1) if m_id else None
        text = chuan_hoa_text(inner)
        if not text:
            continue
        if uid is None or (out and uid == out[-1].uuid):
            if out:
                out[-1].text += " " + text
            continue
        cap = CAP.get(cls, cls)
        m = _SO.match(text) if cap != "noi_dung" else None
        so = m.group(1) if m else ""
        if cap == "chuong":
            vt = {"chuong": so}
        elif cap == "dieu":
            vt = {"chuong": vt.get("chuong", ""), "dieu": so}
        elif cap == "khoan":
            vt = {k: v for k, v in vt.items() if k in ("chuong", "dieu")} | {"khoan": f"khoản {so}"}
        elif cap == "diem":
            giu = ("chuong", "dieu", "khoan")
            vt = {k: v for k, v in vt.items() if k in giu} | {"diem": f"điểm {so}"}
        nhan = " ".join(vt.get(k, "") for k in ("dieu", "khoan", "diem")).strip()
        nhan = nhan or vt.get("chuong", "")
        if cap == "noi_dung":
            nhan = (nhan + " (nội dung)").strip()
        out.append(DonVi(uid, len(out), cap, nhan, text))
    return out


def meta_hash(doc: dict[str, Any]) -> str:
    m = {k: doc.get(k) for k in TRUONG_META if k not in TRUONG_BO_QUA}
    return bam(json.dumps(m, ensure_ascii=False, sort_keys=True))


def nap_trang(con: sqlite3.Connection, vb_id: str, file: str | Path) -> dict[str, Any]:
    """Nạp trang đã tải, so mã băm với lần trước: `lan_dau`, `khong_doi` hoặc `co_doi`."""
    doc, dv, noi_dung = tach_trang(doc_file(file))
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


def so_sanh_don_vi(con: sqlite3.Connection, vb_id: str, moi: list[DonVi]) -> dict[str, Any]:
    cu = {
        r[0]: (r[1], r[2], r[3])
        for r in con.execute(
            "SELECT uuid, text_hash, cap, nhan FROM don_vi WHERE id_vb=?", (vb_id,)
        )
    }
    moi_map = {d.uuid: d for d in moi}
    chung = cu.keys() & moi_map.keys()
    # UUID có thể bị cấp lại khi văn bản được nhập lại; khi đó cần so theo cấp và nhãn (D1).
    if cu and len(chung) < 0.5 * min(len(cu), len(moi_map)):
        return {"canh_bao": "UUID đổi gần hết, cần so theo cấu trúc", "uuid_chung": len(chung)}
    them = sorted((moi_map[u] for u in moi_map.keys() - cu.keys()), key=lambda d: d.thu_tu)
    bot = [cu[u][2] for u in cu.keys() - moi_map.keys()]
    sua = sorted(
        (moi_map[u] for u in chung if cu[u][0] != bam(moi_map[u].text)), key=lambda d: d.thu_tu
    )
    return {
        "them": [d.nhan for d in them][:20],
        "bot": bot[:20],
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


def danh_dau_da_co(con: sqlite3.Connection, legal_db: str, bang: str, cot: str) -> dict[str, int]:
    lg = sqlite3.connect(f"file:{legal_db}?mode=ro", uri=True)
    co = {
        chuan_so_hieu(r[0]) for r in lg.execute(f"SELECT {cot} FROM {bang} WHERE {cot} IS NOT NULL")
    }
    lg.close()
    rows = con.execute("SELECT id, so_hieu_slug FROM url WHERE so_hieu_slug IS NOT NULL").fetchall()
    khop = [(i,) for i, s in rows if khop_tien_to(s, co)]
    con.execute("UPDATE url SET da_co_trong_legal=0")
    con.executemany("UPDATE url SET da_co_trong_legal=1 WHERE id=?", khop)
    con.commit()
    return {"so_hieu_legal": len(co), "khop": len(khop), "url_co_so_hieu": len(rows)}


def thong_ke(con: sqlite3.Connection) -> dict[str, Any]:
    def q(sql: str) -> int:
        return con.execute(sql).fetchone()[0]

    return {
        "url_dang_co": q("SELECT count(*) FROM url WHERE bien_mat=0"),
        "bien_mat": q("SELECT count(*) FROM url WHERE bien_mat=1"),
        "da_tai": q("SELECT count(*) FROM trang"),
        "khop_legal": q("SELECT count(*) FROM url WHERE da_co_trong_legal=1"),
        "can_tai": len(ke_hoach(con, None)),
        "thay_doi": dict(con.execute("SELECT loai, count(*) FROM thay_doi GROUP BY loai")),
    }


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--db", default=DB_MAC_DINH)
    sub = ap.add_subparsers(dest="lenh", required=True)
    s = sub.add_parser("sitemap", help="nạp sitemap đã tải")
    s.add_argument("files", nargs="+")
    s.add_argument("--day-du", action="store_true", help="đã đủ 12 file: đánh dấu URL biến mất")
    k = sub.add_parser("ke-hoach", help="danh sách cần tải")
    k.add_argument("--gioi-han", type=int)
    n = sub.add_parser("nap-trang", help="nạp một trang đã tải")
    n.add_argument("id")
    n.add_argument("file")
    d = sub.add_parser("da-co", help="đánh dấu văn bản đã có trong legal.db")
    d.add_argument("legal_db")
    d.add_argument("--bang", default="documents")
    d.add_argument("--cot", default="so_hieu")
    sub.add_parser("thong-ke")
    a = ap.parse_args(argv)
    con = mo(a.db)
    if a.lenh == "sitemap":
        kq: Any = nap_sitemap(con, a.files, day_du=a.day_du)
    elif a.lenh == "ke-hoach":
        for url, ly_do in ke_hoach(con, a.gioi_han):
            print(f"{ly_do:42} {url}")
        return 0
    elif a.lenh == "nap-trang":
        kq = nap_trang(con, a.id, a.file)
    elif a.lenh == "da-co":
        kq = danh_dau_da_co(con, a.legal_db, a.bang, a.cot)
    else:
        kq = thong_ke(con)
    print(json.dumps(kq, ensure_ascii=False, indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
