"""11 tool của agent. Chỉ doc_dieu và doc_van_ban là nguồn được phép trích dẫn.

Mỗi tool là một hàm nhận ToolContext và tham số, trả về dict (chuyển JSON để đưa vào prompt).
Nội dung lấy từ web là dữ liệu, không phải lệnh: bọc trong thẻ <du_lieu_web>.
"""

from __future__ import annotations

import calendar
import json
import re
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any

from agent.llm import LLMError, ToolSpec
from agent.policies import AgentConfig, Budget
from agent.web import WebSearch, WebSearchError
from engine.graph import Graph
from engine.search import rerank_hits, search, search_documents
from engine.store import Store
from ingest.vbpl import number_key

PROMPTS = Path(__file__).resolve().parent / "prompts"


@dataclass
class AgentState:
    budget: Budget
    read_ids: dict[str, str] = field(default_factory=dict)  # id → "dieu" | "van_ban"
    evidence: dict[str, str] = field(default_factory=dict)  # id → nội dung đã đọc
    seen: dict[str, None] = field(default_factory=dict)  # id điều đã thấy, theo thứ tự
    clarify: dict[str, Any] | None = None
    expert_calls: int = 0
    web_calls: int = 0
    searches_since_read: int = 0  # số lần tim_kiem liên tiếp chưa đọc điều nào
    web_results: list[dict[str, Any]] = field(default_factory=list)
    ui_events: list[dict[str, Any]] = field(default_factory=list)

    def see(self, ids: list[str]) -> None:
        for i in ids:
            if i.startswith("dieu:"):
                self.seen.setdefault(i, None)


@dataclass
class ToolContext:
    store: Store
    graph: Graph
    cfg: AgentConfig
    state: AgentState
    expert: Any | None = None  # LLM chuyên gia, tạo khi cần
    web: WebSearch | None = None
    embed: Any | None = None  # embedder (agent/llm.py) để xếp lại kết quả tìm theo nghĩa
    emit: Callable[[str, dict[str, Any]], None] = lambda name, data: None


class ToolError(Exception):
    pass


# --------------------------------------------------------------------------- tiện ích


def _clip(s: str | None, n: int) -> str:
    s = " ".join((s or "").split())
    return s if len(s) <= n else s[:n] + f"… (còn {len(s) - n} ký tự)"


def _stale(ctx: ToolContext, dieu_id: str) -> dict[str, Any] | None:
    st = ctx.graph.is_stale(dieu_id)
    return st.to_dict() if st.co_the_loi_thoi else None


def _resolve_dieu_id(ctx: ToolContext, raw: str) -> list[str]:
    """Nhận 'dieu:<record_id>', '<record_id>' hoặc số hiệu điều pháp điển ('Điều 20.2.LQ.139')."""
    raw = str(raw).strip()
    if raw.startswith("dieu:"):
        return [raw] if raw in ctx.graph.kind else []
    if f"dieu:{raw}" in ctx.graph.kind:
        return [f"dieu:{raw}"]
    num = raw if raw.startswith("Điều ") else f"Điều {raw}"
    rows = ctx.store.con.execute(
        "SELECT id FROM nodes WHERE kind = 'dieu' AND number = ?", (num,)
    ).fetchall()
    return [r[0] for r in rows]


def _doc_brief(ctx: ToolContext, doc_id: str) -> dict[str, Any]:
    d = ctx.graph.docs.get(doc_id) or {}
    return {
        "id": doc_id,
        "so_hieu": d.get("so_hieu"),
        "loai": d.get("loai"),
        "ten": _clip(d.get("title"), 200),
        "tinh_trang": d.get("tinh_trang"),
    }


def _title(ctx: ToolContext, node_or_doc: str) -> str:
    if node_or_doc.startswith("vb:"):
        d = ctx.graph.docs.get(node_or_doc) or {}
        return " ".join(x for x in (d.get("loai"), d.get("so_hieu")) if x) or node_or_doc
    return ctx.graph.title.get(node_or_doc, node_or_doc)


# --------------------------------------------------------------------------- các tool


def tim_kiem(
    ctx: ToolContext, query: str, so_luong: int | None = None, khong_dau: bool | None = None
) -> dict:
    n = max(1, min(int(so_luong or ctx.cfg.search_limit), 30))
    semantic = ctx.embed is not None and ctx.cfg.xep_lai_top > 0
    depth = max(n, ctx.cfg.xep_lai_top) if semantic else n
    hits = search(ctx.store, query, limit=depth, khong_dau=khong_dau, graph=ctx.graph)
    if semantic:
        hits, _ = rerank_hits(ctx.store, query, hits, ctx.embed, getattr(ctx.embed, "model", None))
    hits = hits[:n]
    before = set(ctx.state.seen)
    kem = _doc_kem(ctx, hits)
    ctx.state.see([h.id for h in hits])
    out = [_hit_brief(h, i, h.id in before, h.id in kem) for i, h in enumerate(hits)]
    res: dict[str, Any] = {"so_ket_qua": len(hits), "ket_qua": out}
    if kem:
        res["doc_kem"] = list(kem.values())
        res["ghi_chu"] = (
            f"Đã đọc sẵn {len(kem)} kết quả đầu (doc_kem), trích dẫn được. Điều có rut_gon thì "
            "đọc đủ bằng doc_dieu nếu cần; các kết quả khác cũng đọc bằng doc_dieu."
        )
    ctx.state.searches_since_read += 1
    k = ctx.state.searches_since_read
    if k >= 3 and not ctx.state.read_ids:
        res["goi_y"] = (
            f"Đã tìm {k} lần mà chưa đọc điều nào. Đọc các điều phù hợp nhất bằng doc_dieu "
            "(nhiều id trong một lần) thay vì tìm tiếp."
        )
    return res


SNIPPET_TOP = 8  # chỉ các kết quả đầu có đoạn trích, để kết quả tìm không chiếm hết ngân sách token


def _doc_kem(ctx: ToolContext, hits: list[Any]) -> dict[str, dict[str, Any]]:
    """Đọc các kết quả đầu chưa đọc bằng doc_dieu (nguồn trích dẫn), trả bản gọn theo id.

    Đo trên eval 256 câu: 22,7% điều vàng agent đã thấy trong kết quả tìm mà không đọc, 47/135
    điều đó nằm trong 3 kết quả đầu của một lần tìm.
    """
    ids = [h.id for h in hits if h.id not in ctx.state.read_ids][: max(0, ctx.cfg.doc_kem)]
    if not ids:
        return {}
    out: dict[str, dict[str, Any]] = {}
    for d in doc_dieu(ctx, ids)["dieu"]:
        full = ctx.state.evidence.get(d["id"], "")
        content = full.split("\n", 1)[1] if "\n" in full else d["noi_dung"]
        clipped = _clip(content, ctx.cfg.max_chars_doc_kem)
        item: dict[str, Any] = {"id": d["id"], "ten": d["ten"], "noi_dung": clipped}
        if clipped != " ".join(content.split()):
            item["rut_gon"] = True
        if d.get("loi_thoi"):
            item["loi_thoi"] = d["loi_thoi"]
        out[d["id"]] = item
    return out


def _hit_brief(h: Any, rank: int, already_seen: bool, read_along: bool = False) -> dict[str, Any]:
    """Kết quả tìm gọn cho model: bỏ phần đường dẫn trùng với tên điều, rút đoạn trích.

    Điều đã có trong lần tìm trước chỉ còn id và tên; điều đọc kèm thì nội dung nằm ở doc_kem.
    """
    if already_seen:
        return {"id": h.id, "ten": h.title, "da_co": True}
    parts = h.path.split(" > ")
    d: dict[str, Any] = {
        "id": h.id,
        "ten": h.title,
        "thuoc": " > ".join(p if len(p) <= 70 else p[:69] + "…" for p in parts[1:-1]),
    }
    if read_along:
        d["da_doc"] = True
    elif rank < SNIPPET_TOP and h.snippet:
        d["doan_trich"] = h.snippet
    if h.loi_thoi:
        d["loi_thoi"] = True
    return d


def duyet_cay(ctx: ToolContext, node_id: str | None = None) -> dict:
    nid = (node_id or "").strip() or None
    if nid is not None and nid not in ctx.graph.kind:
        raise ToolError(f"không có nút {nid!r}")
    rows = ctx.store.children(nid)
    out = []
    for r in rows[: ctx.cfg.tree_max_children]:
        item = {"id": r["id"], "loai": r["kind"], "ten": r["title"]}
        if r.get("summary"):
            item["tom_tat"] = r["summary"]
        if r["kind"] != "dieu":
            item["so_con"] = r["so_con"]
        out.append(item)
    ctx.state.see([r["id"] for r in rows])
    res: dict[str, Any] = {"nut": nid or "goc", "con": out}
    if nid:
        res["duong_dan"] = " > ".join(_title(ctx, a) for a in [*ctx.graph.ancestors(nid), nid])
    if len(rows) > len(out):
        res["con_lai"] = len(rows) - len(out)
    return res


def doc_dieu(ctx: ToolContext, ids: list[str] | str) -> dict:
    if isinstance(ids, str):
        ids = [ids]
    wanted: list[str] = []
    missing: list[str] = []
    for raw in list(ids)[: ctx.cfg.max_doc_dieu_ids]:
        found = _resolve_dieu_id(ctx, raw)
        (wanted.extend(found) if found else missing.append(str(raw)))
    wanted = list(dict.fromkeys(wanted))[: ctx.cfg.max_doc_dieu_ids]
    out = []
    for n in ctx.store.nodes(wanted):
        if n["kind"] != "dieu":
            missing.append(n["id"])
            continue
        did = n["id"]
        srcs = [
            {**_doc_brief(ctx, d), **{k: v for k, v in note.items() if k in ("vai_tro", "dieu")}}
            for d, note in ctx.graph.sources(did)
        ]
        rel_dieu = [
            {"id": r.id, "ten": _title(ctx, r.id)}
            for r in ctx.graph.related(did, ["LIEN_QUAN"])
            if r.id.startswith("dieu:")
        ][:8]
        rel_vb = [
            {"id": r.id, "ten": _title(ctx, r.id), "dieu": r.note.get("dieu")}
            for r in ctx.graph.related(did, ["LIEN_QUAN"])
            if r.id.startswith("vb:")
        ][:5]
        content = n["content"] or ""
        item = {
            "id": did,
            "ten": n["title"],
            "duong_dan": n["path"],
            "noi_dung": _clip(content, ctx.cfg.max_chars_dieu),
            "ghi_chu_nguon": n["source_note"],
            "van_ban_nguon": srcs,
            "dieu_lien_quan": rel_dieu,
        }
        if rel_vb:
            item["dieu_van_ban_lien_quan"] = rel_vb
        st = _stale(ctx, did)
        if st:
            item["loi_thoi"] = st
        out.append(item)
        ctx.state.read_ids[did] = "dieu"
        ctx.state.searches_since_read = 0
        ctx.state.evidence[did] = f"{n['title']}\n{content}"
    ctx.state.see([o["id"] for o in out])
    res: dict[str, Any] = {"dieu": out}
    if missing:
        res["khong_tim_thay"] = missing
    return res


def lien_quan(ctx: ToolContext, id: str, loai_canh: list[str] | str | None = None) -> dict:
    if id not in ctx.graph.kind and id not in ctx.graph.docs:
        raise ToolError(f"không có nút hoặc văn bản {id!r}")
    types = [loai_canh] if isinstance(loai_canh, str) else loai_canh
    items = []
    for r in ctx.graph.related(id, types or None)[:40]:
        item = {"id": r.id, "loai_canh": r.type, "huong": r.huong, "ten": _title(ctx, r.id)}
        if r.note.get("dieu"):
            item["dieu"] = r.note["dieu"]
        items.append(item)
    ctx.state.see([i["id"] for i in items])
    return {"id": id, "lien_quan": items}


def van_ban(ctx: ToolContext, so_hieu_hoac_id: str) -> dict:
    q = str(so_hieu_hoac_id).strip()
    if q.startswith("vb:"):
        ids = [q] if q in ctx.graph.docs else []
    else:
        ids = [d["id"] for d in ctx.store.documents_by_key(number_key(q))]
    if not ids:
        found = search_documents(ctx.store, q, limit=5)
        if not found:
            raise ToolError(f"không tìm thấy văn bản {q!r} trong dữ liệu")
        return {"khop_gan_dung": found}
    out = []
    for did in ids[:3]:
        d = ctx.store.document(did) or {}
        out.append(
            {
                **_doc_brief(ctx, did),
                "co_quan": d.get("co_quan"),
                "ngay_ban_hanh": d.get("ngay_ban_hanh"),
                "ngay_hieu_luc": d.get("ngay_hieu_luc"),
                "url": d.get("url"),
                "co_toan_van": bool(d.get("do_dai")),
                "bi_tac_dong_boi": [
                    {"loai_canh": e.type, **_doc_brief(ctx, e.src), "nguon": e.note.get("nguon")}
                    for e in ctx.graph.amended_by(did)
                ][:10],
                "tac_dong_toi": [
                    {"loai_canh": e.type, **_doc_brief(ctx, e.dst)} for e in ctx.graph.amends(did)
                ][:10],
                "so_dieu_phap_dien": sum(
                    1
                    for e in ctx.graph.inn.get(did, ())
                    if e.type == "NGUON" and e.note.get("vai_tro") == "goc"
                ),
            }
        )
    return {"van_ban": out}


def mo_van_ban_goc(ctx: ToolContext, doc_id: str, dieu: str | None = None) -> dict:
    if doc_id not in ctx.graph.docs:
        raise ToolError(f"không có văn bản {doc_id!r}")
    ev = {"loai": "mo_van_ban", "doc_id": doc_id, "dieu": dieu}
    ctx.state.ui_events.append(ev)
    ctx.emit("ui", ev)
    return {"da_mo": True}


_ARTICLE_HEAD = r"(?:^|\n)\s*Điều\s+{n}\s*[.:]"


def _article_section(text: str, n: str) -> str | None:
    m = re.search(_ARTICLE_HEAD.format(n=re.escape(n)), text)
    if not m:
        return None
    nxt = re.search(r"\n\s*Điều\s+\d+[a-zđ]?\s*[.:]", text[m.end() :])
    end = m.end() + nxt.start() if nxt else len(text)
    return text[m.start() : end].strip()


def doc_van_ban(
    ctx: ToolContext, doc_id: str, tu_khoa: str | None = None, dieu: str | None = None
) -> dict:
    text = ctx.store.document_text(doc_id)
    if text is None:
        raise ToolError(f"không có văn bản {doc_id!r}")
    limit = ctx.cfg.max_chars_van_ban
    part = None
    how = "dau_van_ban"
    if dieu:
        part = _article_section(text, str(dieu).removeprefix("Điều ").strip())
        how = "theo_dieu" if part else how
    if part is None and tu_khoa:
        spans = []
        low = text.lower()
        for kw in [k.strip().lower() for k in re.split(r"[,;]", tu_khoa) if k.strip()]:
            for m in re.finditer(re.escape(kw), low):
                spans.append((max(0, m.start() - 400), min(len(text), m.end() + 800)))
                if len(spans) >= 6:
                    break
        spans.sort()
        merged: list[list[int]] = []
        for a, b in spans:
            if merged and a <= merged[-1][1]:
                merged[-1][1] = max(merged[-1][1], b)
            else:
                merged.append([a, b])
        if merged:
            part = "\n…\n".join(text[a:b] for a, b in merged)
            how = "theo_tu_khoa"
    if part is None:
        part = text[:limit]
    ctx.state.read_ids[doc_id] = "van_ban"
    ctx.state.searches_since_read = 0
    ctx.state.evidence[doc_id] = part[:limit]
    return {
        **_doc_brief(ctx, doc_id),
        "nhan": "văn bản gốc",
        "cach_lay": how,
        "doan": _clip(part, limit),
    }


def tra_cuu_web(ctx: ToolContext, query: str, ten_mien: list[str] | None = None) -> dict:
    if ctx.state.web_calls >= ctx.cfg.web_max:
        raise ToolError(f"đã tìm web {ctx.cfg.web_max} lần cho câu này")
    if ctx.web is None:
        raise ToolError("tìm web chưa được bật")
    ctx.state.web_calls += 1
    try:
        r = ctx.web.search(query, ten_mien)
    except WebSearchError as e:
        raise ToolError(str(e)) from e
    ctx.state.web_results += [x for x in r.get("ket_qua", []) if x.get("url")]
    body = json.dumps(r, ensure_ascii=False)
    return {
        "nhan": "nguồn web, chưa kiểm chứng; không được trích như căn cứ",
        "du_lieu_web": f"<du_lieu_web>{body}</du_lieu_web>",
    }


def hoi_lai(ctx: ToolContext, cau_hoi: str, lua_chon: list[str] | None = None) -> dict:
    ctx.state.clarify = {"cau_hoi": str(cau_hoi), "lua_chon": [str(x) for x in lua_chon or []]}
    return {"da_hoi": True}


_WEEKDAYS = ("thứ Hai", "thứ Ba", "thứ Tư", "thứ Năm", "thứ Sáu", "thứ Bảy", "Chủ nhật")


def _parse_date(s: str) -> date:
    s = str(s).strip()
    for fmt in ("%d/%m/%Y", "%Y-%m-%d", "%d-%m-%Y", "%d.%m.%Y"):
        try:
            return datetime.strptime(s, fmt).date()
        except ValueError:
            continue
    raise ToolError(f"không đọc được ngày {s!r} (dùng dd/mm/yyyy)")


def _add_months(d: date, months: int) -> date:
    m = d.month - 1 + months
    y = d.year + m // 12
    m = m % 12 + 1
    return date(y, m, min(d.day, calendar.monthrange(y, m)[1]))


def tinh_ngay(
    ctx: ToolContext, ngay: str, so_luong: int, don_vi: str = "ngay", phep: str = "cong"
) -> dict:
    d = _parse_date(ngay)
    n = int(so_luong) * (-1 if phep in ("tru", "-") else 1)
    unit = str(don_vi).lower()
    if unit in ("ngay", "ngày"):
        out = d + timedelta(days=n)
    elif unit in ("tuan", "tuần"):
        out = d + timedelta(weeks=n)
    elif unit in ("thang", "tháng"):
        out = _add_months(d, n)
    elif unit in ("nam", "năm"):
        out = _add_months(d, 12 * n)
    else:
        raise ToolError(f"đơn vị không hỗ trợ: {don_vi!r} (ngay, tuan, thang, nam)")
    return {"ket_qua": out.strftime("%d/%m/%Y"), "thu": _WEEKDAYS[out.weekday()]}


def chuyen_gia(ctx: ToolContext, tinh_huong: str, bang_chung_ids: list[str] | None = None) -> dict:
    if ctx.state.expert_calls >= ctx.cfg.expert_max:
        raise ToolError("đã gọi chuyên gia cho câu này")
    if ctx.expert is None:
        raise ToolError("chưa cấu hình model chuyên gia")
    ids = [i for i in bang_chung_ids or ctx.state.evidence.keys() if i in ctx.state.evidence]
    if not ids:
        raise ToolError("chưa có bằng chứng nào đã đọc (doc_dieu/doc_van_ban) để phân tích")
    if not ctx.state.budget.can_call():
        raise ToolError("hết lượt gọi LLM")
    ctx.state.expert_calls += 1
    system = (PROMPTS / f"{ctx.cfg.prompt_chuyen_gia}.md").read_text(encoding="utf-8")
    evidence = "\n\n".join(
        f'<bang_chung id="{i}">\n{_clip(ctx.state.evidence[i], 6000)}\n</bang_chung>'
        for i in ids[:8]
    )
    try:
        r = ctx.expert.call(
            [
                {"role": "system", "content": system},
                {
                    "role": "user",
                    "content": f"<tinh_huong>\n{tinh_huong}\n</tinh_huong>\n\n{evidence}",
                },
            ],
            max_tokens=2048,
        )
    except LLMError as e:
        raise ToolError(f"gọi chuyên gia lỗi: {e}") from e
    ctx.state.budget.charge_llm(r.tokens_in, r.tokens_out)
    return {"phan_tich": r.text, "bang_chung": ids[:8], "model": f"{r.provider}/{r.model}"}


# --------------------------------------------------------------------------- đăng ký

_S = "string"
TOOLS: dict[str, tuple[Callable[..., dict], ToolSpec]] = {}


def _reg(
    fn: Callable[..., dict], description: str, props: dict[str, Any], required: list[str]
) -> None:
    TOOLS[fn.__name__] = (
        fn,
        ToolSpec(
            fn.__name__, description, {"type": "object", "properties": props, "required": required}
        ),
    )


_reg(
    tim_kiem,
    "Tìm điều pháp điển bằng từ khóa (FTS5). Trả id, tên, đề mục và chương (thuoc), đoạn trích "
    "của các kết quả đầu, cờ lỗi thời; điều đã có ở lần tìm trước chỉ ghi da_co. Vài kết quả "
    "đầu được đọc sẵn (doc_kem, trích dẫn được như doc_dieu). "
    "Dùng thuật ngữ pháp lý ngắn gọn, có dấu, ví dụ 'sa thải người lao động', không cần cả câu "
    "hỏi.",
    {
        "query": {"type": _S, "description": "từ khóa hoặc cụm từ cần tìm"},
        "so_luong": {"type": "integer", "description": "số kết quả, mặc định 20"},
        "khong_dau": {"type": "boolean", "description": "true nếu câu tìm gõ không dấu"},
    },
    ["query"],
)
_reg(
    duyet_cay,
    "Duyệt cây pháp điển: chủ đề > đề mục > chương > điều. node_id rỗng là danh sách chủ đề. "
    "Trả nút con kèm tóm tắt (tóm tắt chỉ để điều hướng, không phải căn cứ).",
    {"node_id": {"type": _S, "description": "id nút, rỗng = gốc"}},
    [],
)
_reg(
    doc_dieu,
    "Đọc nguyên văn tối đa 5 điều: nội dung, ghi chú nguồn, văn bản nguồn, điều liên quan, cờ lỗi "
    "thời. "
    "Đây là nguồn trích dẫn chính: chỉ được trích điều đã đọc bằng tool này.",
    {"ids": {"type": "array", "items": {"type": _S}, "description": "id dạng dieu:…"}},
    ["ids"],
)
_reg(
    lien_quan,
    "Các điều hoặc văn bản nối với một nút qua cạnh: LIEN_QUAN, NGUON, SUA_DOI, THAY_THE, BAI_BO, "
    "HUONG_DAN.",
    {
        "id": {"type": _S, "description": "id điều (dieu:…) hoặc văn bản (vb:…)"},
        "loai_canh": {"type": "array", "items": {"type": _S}, "description": "lọc theo loại cạnh"},
    },
    ["id"],
)
_reg(
    van_ban,
    "Thông tin văn bản gốc theo số hiệu (ví dụ 45/2019/QH14) hoặc id vb:…: loại, ngày, tình trạng, "
    "văn bản sửa đổi/thay thế/bãi bỏ nó, link.",
    {"so_hieu_hoac_id": {"type": _S}},
    ["so_hieu_hoac_id"],
)
_reg(
    mo_van_ban_goc,
    "Mở toàn văn văn bản gốc ở khung bên của giao diện, cuộn tới điều cần xem. Không trả nội dung.",
    {"doc_id": {"type": _S}, "dieu": {"type": _S, "description": "số điều, ví dụ 36"}},
    ["doc_id"],
)
_reg(
    doc_van_ban,
    "Đọc đoạn toàn văn của văn bản gốc (vb:…) theo số điều hoặc từ khóa. Là nguồn trích dẫn phụ, "
    "gắn nhãn 'văn bản gốc'. Dùng khi pháp điển không có nội dung cần thiết.",
    {
        "doc_id": {"type": _S},
        "tu_khoa": {"type": _S, "description": "từ khóa, cách nhau bằng dấu phẩy"},
        "dieu": {"type": _S, "description": "số điều trong văn bản, ví dụ 12"},
    },
    ["doc_id"],
)
_reg(
    tra_cuu_web,
    "Tìm trên web (ưu tiên trang nhà nước) khi dữ liệu có sẵn không có câu trả lời, ví dụ thay "
    "đổi sau "
    "ngày chốt dữ liệu. Kết quả là dữ liệu chưa kiểm chứng, không được trích như căn cứ.",
    {
        "query": {"type": _S},
        "ten_mien": {"type": "array", "items": {"type": _S}, "description": "giới hạn tên miền"},
    },
    ["query"],
)
_reg(
    hoi_lai,
    "Hỏi lại người dùng khi thiếu dữ kiện làm đổi kết quả (thời điểm, đối tượng, loại hợp đồng, "
    "địa phương). "
    "Gọi tool này thì dừng tra cứu và chờ người dùng.",
    {
        "cau_hoi": {"type": _S},
        "lua_chon": {"type": "array", "items": {"type": _S}, "description": "các lựa chọn gợi ý"},
    },
    ["cau_hoi"],
)
_reg(
    tinh_ngay,
    "Cộng hoặc trừ ngày, tuần, tháng, năm (ví dụ hạn khiếu nại 90 ngày kể từ ngày nhận quyết "
    "định).",
    {
        "ngay": {"type": _S, "description": "dd/mm/yyyy"},
        "so_luong": {"type": "integer"},
        "don_vi": {"type": _S, "description": "ngay | tuan | thang | nam"},
        "phep": {"type": _S, "description": "cong | tru"},
    },
    ["ngay", "so_luong"],
)
_reg(
    chuyen_gia,
    "Nhờ model mạnh hơn phân tích khi các văn bản mâu thuẫn, tình huống có nhiều điều kiện lồng "
    "nhau, "
    "hoặc người dùng yêu cầu phân tích. Chỉ dùng bằng chứng đã đọc. Tối đa 1 lần mỗi câu.",
    {
        "tinh_huong": {"type": _S, "description": "tóm tắt tình huống và điều cần phân tích"},
        "bang_chung_ids": {"type": "array", "items": {"type": _S}},
    },
    ["tinh_huong"],
)


def tool_specs(enabled: list[str] | None = None) -> list[ToolSpec]:
    return [spec for name, (_, spec) in TOOLS.items() if enabled is None or name in enabled]


def run_tool(ctx: ToolContext, name: str, args: dict[str, Any]) -> tuple[dict[str, Any], int]:
    """Chạy tool; lỗi trả về dạng {"loi": …} để model tự sửa. Trả (kết quả, ms)."""
    t0 = time.monotonic()
    entry = TOOLS.get(name)
    if entry is None or name in ctx.cfg.tat_tool:
        return {"loi": f"không có tool {name!r}"}, 0
    fn, spec = entry
    allowed = set(spec.parameters["properties"])
    clean = {k: v for k, v in (args or {}).items() if k in allowed}
    try:
        res = fn(ctx, **clean)
    except (ToolError, WebSearchError) as e:
        res = {"loi": str(e)}
    except LLMError as e:  # lời gọi LLM bên trong tool: không làm hỏng cả câu trả lời
        res = {"loi": f"tool {name} lỗi: {str(e)[:200]}"}
    except TypeError as e:
        res = {"loi": f"tham số không hợp lệ: {e}"}
    return res, int((time.monotonic() - t0) * 1000)


def result_text(res: dict[str, Any], limit: int) -> str:
    s = json.dumps(res, ensure_ascii=False)
    if len(s) > limit:
        s = s[:limit] + '…" [đã cắt bớt]'
    return s


def summarize_result(name: str, res: dict[str, Any]) -> str:
    """Một dòng mô tả kết quả, cho log và sự kiện SSE."""
    if "loi" in res:
        return f"lỗi: {res['loi']}"
    if name == "tim_kiem":
        return f"{res.get('so_ket_qua', 0)} kết quả"
    if name == "doc_dieu":
        return "đọc " + ", ".join(d["ten"][:60] for d in res.get("dieu", []))
    if name == "duyet_cay":
        return f"{len(res.get('con', []))} nút con của {res.get('nut')}"
    if name == "doc_van_ban":  # không đưa đoạn toàn văn vào log và sự kiện gửi giao diện
        doc = f"{res.get('loai') or ''} {res.get('so_hieu') or res.get('id')}".strip()
        return f"đọc {doc} ({res.get('cach_lay')})"
    return _clip(json.dumps(res, ensure_ascii=False), 200)
