"""Ghép văn bản vbpl.vn với văn bản pháp điển trỏ tới, bằng ItemID. Chạy offline.

Ghi chú nguồn của mỗi điều pháp điển (cột `source_links` trong parquet, build_db đang bỏ) có link
`http://vbpl.vn/TW/Pages/vbpq-toanvan.aspx?ItemID=18562#Chuong_I_Dieu_1`. Giả thuyết: id dạng số
trên vbpl.vn mới (`/van-ban/chi-tiet/{slug}--18562`) chính là ItemID cũ. `bao_cao` đo giả thuyết đó
trên sitemap đã nạp vào vbpl_state.db:
  - bao nhiêu ItemID có mặt trong sitemap;
  - trong số đó, bao nhiêu có số hiệu trong ghi chú khớp số hiệu trong slug;
  - với trang đã tải, bao nhiêu có docNum (số hiệu chính xác) khớp số hiệu trong ghi chú.

Không gửi request nào: chỉ đọc parquet đã tải bằng `make ingest` và file trạng thái.
"""

from __future__ import annotations

import re
import sqlite3
from pathlib import Path
from typing import Any

import pyarrow.parquet as pq

from crawl.doi_chieu_vbpl import chuan_so_hieu

_ITEM_ID = re.compile(r"[?&]ItemID=(\d+)", re.I)
# Số hiệu trong ghi chú: "32/2004/QH11", "112/2017/NĐ-CP", "01/VBHN-BTP".
_SO_HIEU = re.compile(r"\b(\d+[a-zđ]?/(?:\d{4}/)?[A-ZĐ][A-ZĐa-zđ0-9-]*)")


def thu_muc_phap_dien(config: Path | None = None) -> Path:
    """data/hf/<revision ghim của tmquan/phapdien-moj-gov-vn>/documents."""
    from ingest.download import DEFAULT_CONFIG, hf_dir_from_config, load_datasets

    cfg = config or DEFAULT_CONFIG
    ds = {d.key: d for d in load_datasets(cfg)}["phapdien"]
    return hf_dir_from_config(cfg) / ds.revision / "documents"


def doc_item_id(thu_muc: Path) -> dict[str, str | None]:
    """ItemID -> số hiệu (đã chuẩn hóa) đọc từ ghi chú nguồn; None nếu ghi chú không có số hiệu."""
    out: dict[str, str | None] = {}
    for f in sorted(thu_muc.glob("*.parquet")):
        for links in pq.read_table(f, columns=["source_links"]).column(0).to_pylist():
            for link in links or []:
                m = _ITEM_ID.search(link.get("href") or "")
                if not m:
                    continue
                so = _SO_HIEU.search(link.get("text") or "")
                if out.get(m.group(1)) is None:
                    out[m.group(1)] = chuan_so_hieu(so.group(1)) if so else None
    return out


def bao_cao(con: sqlite3.Connection, item_ids: dict[str, str | None]) -> dict[str, Any]:
    url = {
        i: u.split("/chi-tiet/", 1)[-1]
        for i, u in con.execute("SELECT id, url FROM url WHERE bien_mat=0")
    }
    doc_num = {i: s for i, s in con.execute("SELECT id, so_hieu FROM trang") if s}
    trung = sorted(i for i in item_ids if i in url)
    co_so = [i for i in trung if item_ids[i]]
    slug_khop = [i for i in co_so if item_ids[i] in url[i]]
    da_tai = [i for i in co_so if i in doc_num]
    doc_khop = [i for i in da_tai if chuan_so_hieu(doc_num[i]) == item_ids[i]]

    def ty_le(a: int, b: int) -> float | None:
        return round(a / b, 4) if b else None

    lech = [
        {"id": i, "ghi_chu": item_ids[i], "doc_num": doc_num.get(i), "slug": url[i][:80]}
        for i in co_so
        if (i in doc_num and i not in doc_khop) or (i not in doc_num and i not in slug_khop)
    ]
    return {
        "item_id_phap_dien": len(item_ids),
        "url_trong_sitemap": len(url),
        "url_id_so": sum(i.isdigit() for i in url),
        "item_id_co_trong_sitemap": len(trung),
        "ty_le_item_id_co_trong_sitemap": ty_le(len(trung), len(item_ids)),
        "co_so_hieu_trong_ghi_chu": len(co_so),
        "slug_khop_so_hieu": len(slug_khop),
        "ty_le_slug_khop": ty_le(len(slug_khop), len(co_so)),
        "da_tai": len(da_tai),
        "doc_num_khop_so_hieu": len(doc_khop),
        "ty_le_doc_num_khop": ty_le(len(doc_khop), len(da_tai)),
        "vi_du_lech": lech[:15],
        "so_lech": len(lech),
    }


def bang_markdown(bc: dict[str, Any]) -> str:
    """Bảng ngắn để dán vào mô tả PR."""

    def pt(x: float | None) -> str:
        return "–" if x is None else f"{x * 100:.1f}%"

    dong = [
        ("ItemID pháp điển trỏ tới", f"{bc['item_id_phap_dien']:,}"),
        ("URL trong sitemap (id số)", f"{bc['url_trong_sitemap']:,} ({bc['url_id_so']:,})"),
        (
            "ItemID có trong sitemap",
            f"{bc['item_id_co_trong_sitemap']:,} ({pt(bc['ty_le_item_id_co_trong_sitemap'])})",
        ),
        (
            "Số hiệu ghi chú khớp slug",
            f"{bc['slug_khop_so_hieu']:,}/{bc['co_so_hieu_trong_ghi_chu']:,}"
            f" ({pt(bc['ty_le_slug_khop'])})",
        ),
        (
            "Số hiệu ghi chú khớp docNum (đã tải)",
            f"{bc['doc_num_khop_so_hieu']:,}/{bc['da_tai']:,} ({pt(bc['ty_le_doc_num_khop'])})",
        ),
    ]
    return "\n".join(["| | |", "|---|---|", *(f"| {a} | {b} |" for a, b in dong)])
