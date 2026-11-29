"""Tìm kiếm FTS5 trên legal.db: điều (fts_dieu, fts_dieu_kd) và văn bản gốc (fts_van_ban).

Truy vấn: bỏ các cụm hỏi đáp ("như thế nào", "có được không", "bao nhiêu"…), mở rộng bằng bảng
đồng nghĩa (engine/dong_nghia.tsv), rồi ghép các cụm hai âm tiết liền nhau và các âm tiết có
nghĩa thành truy vấn OR. Tiếng Việt viết theo âm tiết nên cụm hai âm tiết ("hợp đồng", "lao
động") đóng vai từ ghép mà không cần thư viện tách từ. Xếp hạng bằng
bm25(fts_dieu, 5.0, 1.0, 2.0): tên điều nặng hơn nội dung. Câu hỏi không dấu thì tra
fts_dieu_kd.
"""

from __future__ import annotations

import itertools
import re
import unicodedata
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from engine.graph import Graph
    from engine.store import Store

_MARKS_RE = re.compile(r"[̀-ͯ]")
SYNONYMS_PATH = Path(__file__).with_name("dong_nghia.tsv")
WEIGHTS = (5.0, 1.0, 2.0)  # title, content, path
MAX_TERMS = 48


def bo_dau(s: str) -> str:
    """Bỏ dấu tiếng Việt, đ → d, chữ thường. Dùng cho fts_dieu_kd và câu hỏi gõ không dấu."""
    s = _MARKS_RE.sub("", unicodedata.normalize("NFD", s))
    return unicodedata.normalize("NFC", s).replace("đ", "d").replace("Đ", "d").lower()


def has_diacritics(s: str) -> bool:
    low = s.lower()
    return bo_dau(low) != low


# Cụm hỏi đáp: bỏ hẳn khỏi câu hỏi trước khi tách âm tiết.
QUESTION_PHRASES = (
    "như thế nào",
    "thế nào",
    "ra sao",
    "có được không",
    "được không",
    "có phải không",
    "có phải",
    "hay không",
    "có không",
    "bao nhiêu",
    "bao lâu",
    "là gì",
    "những gì",
    "gồm những",
    "cho tôi hỏi",
    "cho hỏi",
    "xin hỏi",
    "xin cho tôi hỏi",
    "xin cho hỏi",
    "anh chị cho tôi hỏi",
    "mong được giải đáp",
    "mong được tư vấn",
    "nhờ tư vấn",
    "theo quy định",
    "quy định hiện hành",
    "hiện nay",
    "pháp luật",
    "trường hợp nào",
    "khi nào",
    "ở đâu",
    "ai có",
)
# Hư từ: không làm âm tiết đơn, không ghép cụm.
FUNCTION_WORDS = frozenset(
    [
        "à",
        "ạ",
        "ai",
        "anh",
        "bị",
        "bởi",
        "các",
        "cái",
        "cần",
        "cho",
        "chị",
        "có",
        "của",
        "cũng",
        "đã",
        "đang",
        "đâu",
        "để",
        "đến",
        "được",
        "em",
        "gì",
        "hay",
        "hoặc",
        "không",
        "khi",
        "là",
        "làm",
        "lại",
        "mà",
        "mình",
        "muốn",
        "này",
        "nào",
        "nếu",
        "nhé",
        "những",
        "như",
        "nữa",
        "ơi",
        "phải",
        "ra",
        "rằng",
        "rồi",
        "sao",
        "sẽ",
        "tại",
        "thì",
        "theo",
        "thế",
        "tôi",
        "trên",
        "trong",
        "từ",
        "và",
        "vào",
        "vẫn",
        "về",
        "với",
        "vậy",
        "việc",
        "ví",
        "xin",
        "cùng",
        "hỏi",
        "giúp",
        "bạn",
        "chúng",
        "ta",
        "họ",
        "nó",
        "đó",
        "kia",
        "thôi",
        "mới",
        "rất",
        "quá",
        "lắm",
        "hơn",
        "nhất",
    ]
)


@lru_cache(maxsize=1)
def load_synonyms(path: Path = SYNONYMS_PATH) -> tuple[tuple[str, tuple[str, ...]], ...]:
    out = []
    if path.exists():
        for line in path.read_text(encoding="utf-8").splitlines():
            if not line.strip() or line.startswith("#") or "\t" not in line:
                continue
            k, v = line.split("\t", 1)
            terms = tuple(t.strip().lower() for t in v.split("|") if t.strip())
            out.append((k.strip().lower(), terms))
    # Cụm dài trước để "xin nghỉ việc" khớp trước "nghỉ việc".
    return tuple(sorted(out, key=lambda kv: -len(kv[0])))


def _tokens(s: str) -> list[str]:
    return re.findall(r"\w+", s.lower())


def _quote(term: str) -> str:
    return '"' + term.replace('"', '""') + '"'


@dataclass(frozen=True)
class Query:
    fts: str  # biểu thức MATCH
    terms: tuple[str, ...]  # các cụm/âm tiết đã dùng, để làm đoạn trích
    khong_dau: bool


def build_query(question: str, khong_dau: bool | None = None) -> Query | None:
    """Biểu thức FTS5 cho câu hỏi. None nếu không còn từ nào có nghĩa."""
    if khong_dau is None:
        khong_dau = not has_diacritics(question)
    norm = (lambda s: bo_dau(s)) if khong_dau else (lambda s: s.lower())
    text = " " + " ".join(_tokens(norm(question))) + " "
    extra: list[str] = []
    for k, terms in load_synonyms():
        kk = " " + " ".join(_tokens(norm(k))) + " "
        if kk in text:
            extra += [" ".join(_tokens(norm(t))) for t in terms]
    for p in QUESTION_PHRASES:
        text = text.replace(" " + " ".join(_tokens(norm(p))) + " ", " | ")
    fw = {norm(w) for w in FUNCTION_WORDS}
    phrases: list[str] = []
    singles: list[str] = []
    for chunk in text.split("|"):
        toks = chunk.split()
        for a, b in itertools.pairwise(toks):
            if a not in fw and b not in fw:
                phrases.append(f"{a} {b}")
        singles += [t for t in toks if t not in fw and (len(t) > 1 or t.isdigit())]
    terms = list(dict.fromkeys([*extra, *phrases, *singles]))[:MAX_TERMS]
    if not terms:
        return None
    return Query(" OR ".join(_quote(t) for t in terms), tuple(terms), khong_dau)


@dataclass
class Hit:
    id: str
    title: str
    path: str
    snippet: str
    score: float
    loi_thoi: dict | None = None

    def to_dict(self) -> dict:
        d = {
            "id": self.id,
            "ten": self.title,
            "duong_dan": self.path,
            "doan_trich": self.snippet,
        }
        if self.loi_thoi is not None:
            d["loi_thoi"] = self.loi_thoi
        return d


def _snippet_from(content: str, terms: tuple[str, ...], khong_dau: bool, width: int = 220) -> str:
    """Đoạn trích quanh lần xuất hiện đầu tiên của một cụm trong nội dung gốc (có dấu)."""
    flat = " ".join(content.split())
    probe = "".join(bo_dau(c) or c for c in flat) if khong_dau else flat.lower()
    best = -1
    for t in terms:
        i = probe.find(t)
        if i >= 0 and (best < 0 or i < best):
            best = i
    if best < 0:
        return flat[:width] + ("…" if len(flat) > width else "")
    a = max(0, best - width // 3)
    b = min(len(flat), a + width)
    return ("…" if a else "") + flat[a:b] + ("…" if b < len(flat) else "")


def search(
    store: Store,
    question: str,
    limit: int = 20,
    khong_dau: bool | None = None,
    graph: Graph | None = None,
) -> list[Hit]:
    """Tối đa `limit` điều khớp nhất, kèm đường dẫn, đoạn trích và cờ lỗi thời (nếu có graph)."""
    q = build_query(question, khong_dau)
    if q is None:
        return []
    con = store.con
    if q.khong_dau:
        rows = con.execute(
            "SELECT k.node_id, n.title, n.path, n.content, bm25(fts_dieu_kd, 0.0, ?, ?) AS s "
            "FROM fts_dieu_kd k JOIN nodes n ON n.id = k.node_id "
            "WHERE fts_dieu_kd MATCH ? ORDER BY s LIMIT ?",
            (WEIGHTS[0], WEIGHTS[1], q.fts, limit),
        ).fetchall()
        hits = [
            Hit(r[0], r[1], r[2], _snippet_from(r[3] or "", q.terms, True), -float(r[4]))
            for r in rows
        ]
    else:
        rows = con.execute(
            "SELECT n.id, n.title, n.path, "
            "snippet(fts_dieu, 1, '«', '»', '…', 24) AS sn, bm25(fts_dieu, ?, ?, ?) AS s "
            "FROM fts_dieu JOIN nodes n ON n.rowid = fts_dieu.rowid "
            "WHERE fts_dieu MATCH ? ORDER BY s LIMIT ?",
            (*WEIGHTS, q.fts, limit),
        ).fetchall()
        hits = [Hit(r[0], r[1], r[2], " ".join((r[3] or "").split()), -float(r[4])) for r in rows]
    if graph is not None:
        for h in hits:
            st = graph.is_stale(h.id)
            h.loi_thoi = st.to_dict() if st.co_the_loi_thoi else None
    return hits


def rerank_hits(
    store: Store, question: str, hits: list[Hit], embed: Any, model: str | None = None
) -> tuple[list[Hit], bool]:
    """Xếp lại hits theo nghĩa bằng vector điều trong legal.db (engine/vectors.py).

    Trả (hits, đã xếp lại). Giữ nguyên thứ tự FTS khi legal.db không có vector của đúng model
    hoặc embedding lỗi (ví dụ Ollama không chạy).
    """
    from engine import vectors

    if not hits or embed is None:
        return hits, False
    if model is not None and store.meta().get("embed_model") != model:
        return hits, False
    vecs = vectors.load(store.con, [h.id for h in hits])
    if not vecs:
        return hits, False
    try:
        qv = embed([question])[0]
    except Exception:  # embedding chỉ để xếp hạng: lỗi thì dùng thứ tự FTS
        return hits, False
    order = vectors.rerank(qv, [h.id for h in hits], vecs)
    by_id = {h.id: h for h in hits}
    return [by_id[i] for i in order], True


def search_documents(store: Store, question: str, limit: int = 10) -> list[dict]:
    """Văn bản gốc khớp nhất trong fts_van_ban (tên nặng hơn toàn văn)."""
    q = build_query(question, khong_dau=False)
    if q is None:
        return []
    rows = store.con.execute(
        "SELECT d.id, d.so_hieu, d.loai, d.title, "
        "snippet(fts_van_ban, 1, '«', '»', '…', 24), bm25(fts_van_ban, 5.0, 1.0) AS s "
        "FROM fts_van_ban JOIN documents d ON d.rowid = fts_van_ban.rowid "
        "WHERE fts_van_ban MATCH ? ORDER BY s LIMIT ?",
        (q.fts, limit),
    ).fetchall()
    return [
        {
            "id": r[0],
            "so_hieu": r[1],
            "loai": r[2],
            "ten": r[3],
            "doan_trich": " ".join(r[4].split()),
        }
        for r in rows
    ]
