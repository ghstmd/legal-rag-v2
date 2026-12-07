"""Dựng trang vbpl.vn giả cho test crawl: cùng cấu trúc RSC với trang thật."""

from __future__ import annotations

import json
from pathlib import Path

VBPL = Path(__file__).parent / "fixtures" / "vbpl"
TRANG_MAU = VBPL / "127367.html.gz"  # Nghị định 112/2017/NĐ-CP


def trang(doc: dict, noi_dung: str) -> str:
    """initialDoc trỏ tới khối T chứa toàn văn; sau khối T còn một dòng khác."""
    doc = {**doc, "documentContent": {"content": "$2b"}}
    n = len(noi_dung.encode("utf-8"))
    payload = [
        '0:{"x":1,"initialDoc":' + json.dumps(doc, ensure_ascii=False) + "}\n",
        f"2b:T{n:x},{noi_dung}",
        '3:["phần sau khối T"]\n',
    ]
    return "".join(
        f"<script>self.__next_f.push([1,{json.dumps(p, ensure_ascii=False)}])</script>"
        for p in payload
    )


def html(*doan: tuple[str, str, str]) -> str:
    """Các đoạn prov-*: (class không có tiền tố, uuid, text)."""
    return "".join(f'<p class="prov-{c}" id="{u}">{t}</p>' for c, u, t in doan)


DOC = {"id": "9001", "docNum": "1/2026/NĐ-CP", "effStatus": {"code": "CHL"}, "viewCount": 1}
NOI_DUNG = html(
    ("chapter", "c1", "Chương I"),
    ("article", "d1", "Điều 1. Phạm vi điều chỉnh"),
    ("clause", "k1", "1. Khoản một."),
    ("item", "a1", "a) Điểm a."),
    ("clause", "k2", "2. Khoản hai."),
)
