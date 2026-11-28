"""Đọc parquet pháp điển, dựng cây nút và phân giải ghi chú "có nội dung liên quan".

Chỉ có hàm thuần, không đụng SQLite. `pipeline/build_db.py` ghi kết quả vào legal.db.

Cây: chủ đề > đề mục > chương > điều. Chương không phải một tầng trong dữ liệu gốc:
nút chương dựng từ `chapter_title` của từng điều. Điều không có chương thì gắn thẳng vào đề mục.
Khóa điều là `record_id`, vì `article_id` bị trùng (cả trong cùng một đề mục).
"""

from __future__ import annotations

import json
import re
from collections import defaultdict
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pyarrow.parquet as pq

from ingest.download import MANIFEST

TABLES = ("documents", "tree_nodes", "subjects", "ontology_topics")
PATH_SEP = " > "


class PhapdienError(Exception):
    pass


# --------------------------------------------------------------------------- đọc


@dataclass(frozen=True)
class PhapdienTables:
    revision: str
    documents: list[
        dict[str, Any]
    ]  # giữ đúng thứ tự dòng: shard theo tên file, rồi thứ tự trong shard
    tree_nodes: list[dict[str, Any]]
    subjects: list[dict[str, Any]]
    ontology_topics: list[dict[str, Any]]


def _read_dir(d: Path) -> list[dict[str, Any]]:
    files = sorted(d.glob("*.parquet"))
    if not files:
        raise PhapdienError(f"không có file parquet trong {d}; chạy `make ingest` trước")
    rows: list[dict[str, Any]] = []
    for f in files:
        rows.extend(pq.read_table(f).to_pylist())
    return rows


def load_tables(hf_root: Path, revision: str) -> PhapdienTables:
    """Đọc các bảng pháp điển đã tải ở hf_root/<revision>/. Kiểm tra manifest đúng revision."""
    rev_dir = hf_root / revision
    manifest = rev_dir / MANIFEST
    if not manifest.exists():
        raise PhapdienError(f"không có {manifest}; chạy `make ingest` trước")
    got = json.loads(manifest.read_text(encoding="utf-8")).get("revision")
    if got != revision:
        raise PhapdienError(f"{manifest}: revision {got!r} khác revision trong config {revision!r}")
    data = {t: _read_dir(rev_dir / t) for t in TABLES}
    return PhapdienTables(revision=revision, **data)


# --------------------------------------------------------------------------- cây


@dataclass(frozen=True)
class Node:
    id: str
    parent_id: str | None
    kind: str  # chu_de | de_muc | chuong | dieu
    ordinal: int  # thứ tự trong nút cha, bắt đầu từ 1
    number: str | None
    title: str
    path: str
    content: str | None = None
    source_note: str | None = None
    related_note: str | None = None
    source_url: str | None = None
    summary: str | None = None  # tóm tắt sinh offline (đề mục, chương), nạp lúc build


CHAPTER_NUMBER_RE = re.compile(r"^(?:Chương|CHƯƠNG)\s+([IVXLCDM]+)\b")


def topic_node_id(number: int) -> str:
    return f"cd:{number}"


def subject_node_id(subject_id: str) -> str:
    return f"dm:{subject_id}"


def dieu_node_id(record_id: str) -> str:
    return f"dieu:{record_id}"


def chapter_number(title: str) -> str | None:
    m = CHAPTER_NUMBER_RE.match(title)
    return m.group(1) if m else None


def _clean(s: str | None) -> str | None:
    if s is None:
        return None
    s = s.strip()
    return s or None


def build_nodes(t: PhapdienTables) -> list[Node]:
    """Mọi nút của cây, cha đứng trước con. Điều có đề mục không nằm trong cây bị bỏ qua
    (build_db kiểm tra và báo riêng)."""
    topics = sorted((r for r in t.tree_nodes if r["kind"] == "topic"), key=lambda r: r["number"])
    topic_id = {r["node_id"]: topic_node_id(r["number"]) for r in topics}
    topic_path = {r["node_id"]: r["title"].strip() for r in topics}

    nodes: list[Node] = [
        Node(topic_id[r["node_id"]], None, "chu_de", i, str(r["number"]), title, title)
        for i, r in enumerate(topics, 1)
        for title in [topic_path[r["node_id"]]]
    ]

    subjects_by_topic: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for r in t.tree_nodes:
        if r["kind"] == "subject" and r["parent_id"] in topic_id:
            subjects_by_topic[r["parent_id"]].append(r)
    subject_path: dict[str, str] = {}
    for tid, subs in subjects_by_topic.items():
        for i, r in enumerate(sorted(subs, key=lambda r: r["number"]), 1):
            title = r["title"].strip()
            path = topic_path[tid] + PATH_SEP + title
            subject_path[r["node_id"]] = path
            nodes.append(
                Node(
                    subject_node_id(r["node_id"]),
                    topic_id[tid],
                    "de_muc",
                    i,
                    str(r["number"]),
                    title,
                    path,
                )
            )

    docs_by_subject: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for d in t.documents:
        if d["subject_id"] in subject_path:
            docs_by_subject[d["subject_id"]].append(d)

    for sid, docs in docs_by_subject.items():
        dm = subject_node_id(sid)
        chapters: dict[str, tuple[str, str]] = {}  # chapter_title -> (id, path)
        ordinal: dict[str, int] = defaultdict(int)  # nút cha -> số con đã cấp
        for d in docs:
            ch_title = _clean(d.get("chapter_title"))
            if ch_title is None:
                parent, parent_path = dm, subject_path[sid]
            else:
                if ch_title not in chapters:
                    ordinal[dm] += 1
                    ch_id = f"ch:{sid}:{len(chapters) + 1}"
                    ch_path = subject_path[sid] + PATH_SEP + ch_title
                    chapters[ch_title] = (ch_id, ch_path)
                    nodes.append(
                        Node(
                            ch_id,
                            dm,
                            "chuong",
                            ordinal[dm],
                            chapter_number(ch_title),
                            ch_title,
                            ch_path,
                        )
                    )
                parent, parent_path = chapters[ch_title]
            ordinal[parent] += 1
            title = _clean(d.get("article_title")) or d["article_id"]
            nodes.append(
                Node(
                    id=dieu_node_id(d["record_id"]),
                    parent_id=parent,
                    kind="dieu",
                    ordinal=ordinal[parent],
                    number=d["article_id"],
                    title=title,
                    path=parent_path + PATH_SEP + title,
                    content=d.get("content_text"),
                    source_note=_clean(d.get("source_note_text")),
                    related_note=_clean(d.get("related_note_text")),
                    source_url=d.get("source_url"),
                )
            )
    return nodes


# --------------------------------------------------------------------------- ghi chú liên quan

# "(Điều này có nội dung liên quan đến A ; B ; … )". Phạm vi có thể là Chương, Mục, ...
NOTE_RE = re.compile(
    r"^\((Điều|Chương|Mục|Tiểu mục|Phần) này có nội dung liên quan đến\s*(.*?)\s*\)$", re.S
)
SCOPES = {"Điều": "dieu", "Chương": "chuong", "Mục": "muc", "Tiểu mục": "tieu_muc", "Phần": "phan"}
# Các mục cách nhau bằng " ; ". Tên điều có thể chứa ";" nhưng không có dấu cách phía trước.
ITEM_SEP_RE = re.compile(r"\s+;\s+")
# Số hiệu điều pháp điển: "Điều <chủ đề>.<đề mục>.<loại văn bản>.<số>[.<số>…]"
PD_ITEM_RE = re.compile(r"^(Điều \d+\.\d+\.[A-ZĐ]+(?:\.\d+[a-z]?)+)(?:\.\s*(.*))?$", re.S)
# Tham chiếu tới cả một chương, mục, phần: không nối được vào một điều.
STRUCT_ITEM_RE = re.compile(r"^(?:Chương|CHƯƠNG|Mục|MỤC|Tiểu mục|Phần|PHẦN)\s")
# Mảnh vụn trong dữ liệu gốc, ví dụ "đến ; ; của ; Điều …": không có đích nào.
EMPTY_ITEM_RE = re.compile(r"^[;\s]*(?:của)?[;\s]*$")


@dataclass(frozen=True)
class RefItem:
    raw: str
    kind: str  # phap_dien | ngoai_phap_dien | chuong_muc | rong | khong_phan_tich
    article_id: str | None = None
    rest: str = ""  # phần chữ sau số hiệu: tên điều, có khi kèm "của Luật …"


@dataclass(frozen=True)
class RelatedNote:
    pham_vi: str  # dieu | chuong | muc | tieu_muc | phan
    items: tuple[RefItem, ...]


def parse_item(raw: str) -> RefItem:
    raw = raw.strip()
    m = PD_ITEM_RE.match(raw)
    if m:
        return RefItem(raw, "phap_dien", m.group(1), (m.group(2) or "").strip())
    if raw.startswith("Điều "):
        # "Điều 12. Nơi cư trú … của Luật 81/2006/QH11 …": điều của văn bản gốc, để phần vbpl xử lý.
        return RefItem(raw, "ngoai_phap_dien")
    if STRUCT_ITEM_RE.match(raw):
        return RefItem(raw, "chuong_muc")
    if EMPTY_ITEM_RE.match(raw):
        return RefItem(raw, "rong")
    return RefItem(raw, "khong_phan_tich")


def parse_related_note(text: str | None) -> RelatedNote | None:
    """Tách ghi chú thành các mục. None nếu ghi chú không đúng khung."""
    if not text:
        return None
    m = NOTE_RE.match(text.strip())
    if not m:
        return None
    items = tuple(parse_item(p) for p in ITEM_SEP_RE.split(m.group(2)) if p.strip())
    return RelatedNote(SCOPES[m.group(1)], items) if items else None


# --------------------------------------------------------------------------- phân giải


@dataclass(frozen=True)
class DieuRef:
    record_id: str
    subject_id: str
    topic_id: str
    article_id: str
    title_rest: str  # tên điều, đã bỏ số hiệu ở đầu


@dataclass(frozen=True)
class Resolution:
    # duy_nhat | tieu_de | cung_de_muc | cung_chu_de | tu_tham_chieu | khong_tim_thay | mo_ho
    status: str
    dst: str | None = None  # record_id
    candidates: tuple[str, ...] = ()
    title_mismatch: bool = False

    @property
    def resolved(self) -> bool:
        return self.dst is not None


RESOLVED = ("duy_nhat", "tieu_de", "cung_de_muc", "cung_chu_de")


def _norm_title(s: str) -> str:
    return " ".join(s.split()).rstrip(". ").casefold()


def _title_rest(article_title: str | None, article_id: str) -> str:
    t = (article_title or "").strip()
    if t.startswith(article_id):
        t = t[len(article_id) :]
    return t.lstrip(". ").strip()


class DieuIndex:
    """Tra điều theo article_id (có thể ra nhiều điều)."""

    def __init__(self, documents: Iterable[dict[str, Any]]):
        self.by_article: dict[str, list[DieuRef]] = defaultdict(list)
        self.by_record: dict[str, DieuRef] = {}
        for d in documents:
            ref = DieuRef(
                record_id=d["record_id"],
                subject_id=d["subject_id"],
                topic_id=d["topic_id"],
                article_id=d["article_id"],
                title_rest=_norm_title(_title_rest(d.get("article_title"), d["article_id"])),
            )
            self.by_article[ref.article_id].append(ref)
            self.by_record[ref.record_id] = ref


def _title_filter(pool: list[DieuRef], rest: str) -> list[DieuRef]:
    """Ứng viên có tên khớp phần chữ của mục. Có khớp nguyên văn thì chỉ giữ các ứng viên đó;
    không thì giữ các ứng viên mà mục bắt đầu bằng tên của chúng (mục hay kèm "của Luật …")."""
    r = _norm_title(rest)
    if not r:
        return []
    exact = [c for c in pool if c.title_rest and c.title_rest == r]
    if exact:
        return exact
    return [c for c in pool if c.title_rest and r.startswith(c.title_rest)]


def resolve(item: RefItem, src: DieuRef, index: DieuIndex) -> Resolution:
    """Phân giải một mục pháp điển thành một điều. Không đoán: còn nhiều ứng viên thì `mo_ho`.

    Lọc lần lượt theo tên điều, cùng đề mục, cùng chủ đề. Bộ lọc chỉ áp dụng khi nó thu hẹp
    được danh sách mà không làm rỗng. Cách phân giải là bộ lọc cuối cùng đã thu hẹp.
    """
    assert item.kind == "phap_dien" and item.article_id
    pool = list(index.by_article.get(item.article_id, ()))
    if not pool:
        return Resolution("khong_tim_thay")
    method = "duy_nhat"
    filters = (
        ("tieu_de", lambda p: _title_filter(p, item.rest)),
        ("cung_de_muc", lambda p: [c for c in p if c.subject_id == src.subject_id]),
        ("cung_chu_de", lambda p: [c for c in p if c.topic_id == src.topic_id]),
    )
    for name, f in filters:
        if len(pool) == 1:
            break
        narrowed = f(pool)
        if narrowed and len(narrowed) < len(pool):
            pool, method = narrowed, name
    if len(pool) > 1:
        return Resolution("mo_ho", candidates=tuple(c.record_id for c in pool))
    dst = pool[0]
    if dst.record_id == src.record_id:
        return Resolution("tu_tham_chieu")
    mismatch = (
        method == "duy_nhat"
        and bool(_norm_title(item.rest))
        and bool(dst.title_rest)
        and not _title_filter([dst], item.rest)
    )
    return Resolution(method, dst=dst.record_id, title_mismatch=mismatch)
