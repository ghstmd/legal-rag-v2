"""Đọc câu trả lời JSON của model, kiểm tra trích dẫn bằng code (không dùng LLM), render markdown.

Quy tắc:
- Chỉ trích được điều đã đọc bằng doc_dieu (id "dieu:…") và văn bản đã đọc bằng doc_van_ban
  (id "vb:…", gắn nhãn "văn bản gốc"). Mọi id phải nằm trong read_ids của phiên.
- Mọi ý về nội dung luật phải có ít nhất một id. Ý chung (chào hỏi, giải thích khái niệm chung,
  hướng dẫn tra cứu) đánh dấu "chung": true thì không cần.
- Điều có cờ lỗi thời thì thêm cảnh báo.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from typing import Any

BEHAVIORS = ("tra_loi", "hoi_lai", "tu_choi")
ID_RE = re.compile(r"^(dieu|vb):[\w\-]+$")


@dataclass
class Point:
    noi_dung: str
    trich_dan: list[str] = field(default_factory=list)
    chung: bool = False


@dataclass
class Draft:
    loai: str = "tra_loi"
    y: list[Point] = field(default_factory=list)
    canh_bao: list[str] = field(default_factory=list)
    cau_hoi_lai: str | None = None
    lua_chon: list[str] = field(default_factory=list)


@dataclass(frozen=True)
class Problem:
    kind: str  # id_chua_doc | id_sai_dang | thieu_can_cu
    y_index: int
    id: str | None = None

    def message(self) -> str:
        if self.kind == "id_chua_doc":
            return (
                f"Ý {self.y_index + 1} trích {self.id} nhưng chưa đọc nó bằng doc_dieu/doc_van_ban."
            )
        if self.kind == "id_sai_dang":
            return f"Ý {self.y_index + 1} có id sai dạng: {self.id!r} (cần 'dieu:…' hoặc 'vb:…')."
        return f"Ý {self.y_index + 1} nói về nội dung luật nhưng không có trích dẫn."


def _extract_json(text: str) -> Any:
    t = text.strip()
    fence = re.search(r"```(?:json)?\s*(.*?)```", t, re.S)
    if fence:
        t = fence.group(1).strip()
    try:
        return json.loads(t)
    except json.JSONDecodeError:
        pass
    a, b = t.find("{"), t.rfind("}")
    if a >= 0 and b > a:
        try:
            return json.loads(t[a : b + 1])
        except json.JSONDecodeError:
            return None
    return None


_BULLET_RE = re.compile(r"^(?:[-*•+]\s+)+")


def _clean_point(s: str) -> str:
    """Bỏ gạch đầu dòng model tự thêm (render đã thêm), để không thành "- - …"."""
    return _BULLET_RE.sub("", s.strip()).strip()


def parse_answer(text: str) -> Draft | None:
    """Câu trả lời cuối của model ở dạng JSON. Sai dạng thì None."""
    obj = _extract_json(text or "")
    if not isinstance(obj, dict):
        return None
    loai = obj.get("loai", "tra_loi")
    if loai not in BEHAVIORS:
        loai = "tra_loi"
    points = []
    for p in obj.get("y") or []:
        if isinstance(p, str):
            if _clean_point(p):
                points.append(Point(_clean_point(p)))
        elif isinstance(p, dict) and _clean_point(str(p.get("noi_dung") or "")):
            ids = p.get("trich_dan") or []
            if isinstance(ids, str):
                ids = [ids]
            points.append(
                Point(
                    _clean_point(str(p["noi_dung"])),
                    [str(i).strip() for i in ids if str(i).strip()],
                    bool(p.get("chung")),
                )
            )
    warnings = [str(w) for w in obj.get("canh_bao") or [] if str(w).strip()]
    choices = [str(c) for c in obj.get("lua_chon") or [] if str(c).strip()]
    return Draft(loai, points, warnings, obj.get("cau_hoi_lai"), choices)


def check_citations(draft: Draft, read_ids: set[str] | dict[str, Any]) -> list[Problem]:
    problems: list[Problem] = []
    if draft.loai != "tra_loi":
        return problems
    for i, p in enumerate(draft.y):
        for cid in p.trich_dan:
            if not ID_RE.match(cid):
                problems.append(Problem("id_sai_dang", i, cid))
            elif cid not in read_ids:
                problems.append(Problem("id_chua_doc", i, cid))
        if not p.chung and not p.trich_dan:
            problems.append(Problem("thieu_can_cu", i))
    return problems


def feedback(problems: list[Problem]) -> str:
    lines = ["Câu trả lời chưa đạt kiểm tra trích dẫn:"]
    lines += [f"- {p.message()}" for p in problems]
    lines.append(
        "Hãy đọc thêm điều cần thiết bằng doc_dieu nếu cần, rồi trả lời lại đúng định dạng JSON. "
        "Ý nào không có căn cứ thì bỏ, hoặc nói rõ là chưa tra được."
    )
    return "\n".join(lines)


def finalize(
    draft: Draft,
    read_ids: set[str] | dict[str, Any],
    stale: dict[str, dict[str, Any]] | None = None,
) -> tuple[Draft, list[str]]:
    """Bỏ id không hợp lệ và ý thiếu căn cứ; thêm cảnh báo lỗi thời. Trả về (draft, ghi_chu)."""
    notes: list[str] = []
    if draft.loai != "tra_loi":
        return draft, notes
    kept: list[Point] = []
    dropped = 0
    for p in draft.y:
        ids = [c for c in dict.fromkeys(p.trich_dan) if ID_RE.match(c) and c in read_ids]
        if not ids and not p.chung:
            dropped += 1
            continue
        kept.append(Point(p.noi_dung, ids, p.chung and not ids))
    if dropped:
        notes.append(f"Đã bỏ {dropped} ý không có căn cứ đã đọc.")
    warnings = list(draft.canh_bao)
    for cid in dict.fromkeys(c for p in kept for c in p.trich_dan):
        st = (stale or {}).get(cid)
        if st and st.get("co_the_loi_thoi"):
            newer = [r.get("so_hieu") for r in st.get("ly_do", []) if r.get("so_hieu")]
            msg = f"{cid}: nội dung có thể đã thay đổi"
            if newer:
                msg += f" (xem {', '.join(dict.fromkeys(newer))})"
            warnings.append(msg)
    return Draft(
        draft.loai, kept, list(dict.fromkeys(warnings)), draft.cau_hoi_lai, draft.lua_chon
    ), notes


def render_markdown(
    draft: Draft,
    cite_meta: dict[str, dict[str, Any]],
    notes: list[str] | None = None,
    web: list[dict[str, Any]] | None = None,
) -> str:
    """Markdown cho giao diện: mỗi ý một dòng, trích dẫn dạng [n], danh sách nguồn ở cuối."""
    if draft.loai == "hoi_lai":
        lines = [draft.cau_hoi_lai or "Bạn cho biết thêm thông tin để tôi trả lời chính xác hơn?"]
        lines += [f"- {c}" for c in draft.lua_chon]
        return "\n".join(lines)
    order: dict[str, int] = {}
    lines: list[str] = []
    for p in draft.y:
        refs = []
        for cid in p.trich_dan:
            order.setdefault(cid, len(order) + 1)
            refs.append(f"[{order[cid]}]")
        lines.append(f"- {p.noi_dung}{' ' + ''.join(refs) if refs else ''}")
    if not lines and draft.loai == "tra_loi":
        lines.append("- Chưa tìm được căn cứ trong dữ liệu để trả lời câu này.")
    if draft.canh_bao:
        lines += ["", *[f"> ⚠ {w}" for w in draft.canh_bao]]
    for n in notes or []:
        lines += ["", f"_{n}_"]
    if order:
        lines += ["", "**Căn cứ:**"]
        for cid, i in order.items():
            m = cite_meta.get(cid, {})
            label = m.get("ten") or cid
            if cid.startswith("vb:"):
                label = (f"[{label}]({m['url']})" if m.get("url") else label) + " (văn bản gốc)"
            lines.append(f"{i}. {label}")
    if web:
        lines += ["", "**Nguồn web, chưa kiểm chứng:**"]
        for w in web:
            lines.append(f"- [{w.get('tieu_de') or w.get('url')}]({w.get('url')})")
    return "\n".join(lines)
