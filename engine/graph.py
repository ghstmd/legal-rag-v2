"""Graph engine tự viết: cây pháp điển và các cạnh nạp vào dict trong RAM.

Nội dung điều vẫn ở trên đĩa (legal.db), chỉ đọc khi cần. Duyệt theo BFS có chống vòng lặp và
giới hạn độ sâu.

Cờ lỗi thời (`is_stale`): một điều "có thể đã thay đổi" khi văn bản gốc của nó bị một văn bản
khác trong bộ vbpl thay thế, bãi bỏ hoặc sửa đổi, mà văn bản đó chưa có trong ghi chú nguồn của
điều. Chỉ tính các quan hệ tìm trong toàn văn vbpl (trích yếu, điều khoản hiệu lực): các sửa đổi
nêu trong ghi chú nguồn đã được pháp điển cập nhật vào nội dung điều. Thêm tình trạng "Hết hiệu
lực" của văn bản gốc khi bộ vbpl có (khoảng 3,5% dòng).
"""

from __future__ import annotations

import re
from collections import defaultdict, deque
from collections.abc import Iterable
from dataclasses import dataclass, field
from typing import Any

from engine.store import Store

# Quan hệ tìm trong toàn văn vbpl (xem ingest/vbpl.py), khác với quan hệ lấy từ ghi chú pháp điển.
VBPL_RULES = {"trich_yeu", "hieu_luc_thay_the", "hieu_luc_bai_bo", "het_hieu_luc"}
STRONG_TYPES = {"THAY_THE", "BAI_BO"}
DOC_TYPES = ("SUA_DOI", "THAY_THE", "BAI_BO", "HUONG_DAN")


@dataclass(frozen=True)
class Edge:
    src: str
    dst: str
    type: str
    note: dict[str, Any]


@dataclass(frozen=True)
class Related:
    id: str
    type: str
    huong: str  # "ra" (id → đích) hoặc "vao" (nguồn → id)
    depth: int
    note: dict[str, Any]


@dataclass
class Stale:
    co_the_loi_thoi: bool = False
    muc: str | None = None  # "manh" (thay thế, bãi bỏ, hết hiệu lực) | "yeu" (sửa đổi)
    ly_do: list[dict[str, Any]] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {"co_the_loi_thoi": self.co_the_loi_thoi, "muc": self.muc, "ly_do": self.ly_do}


class Graph:
    def __init__(self) -> None:
        self.parent: dict[str, str | None] = {}
        self.kind: dict[str, str] = {}
        self.title: dict[str, str] = {}
        self.number: dict[str, str | None] = {}
        self._children: dict[str | None, list[str]] = defaultdict(list)
        self.out: dict[str, list[Edge]] = defaultdict(list)
        self.inn: dict[str, list[Edge]] = defaultdict(list)
        self.docs: dict[str, dict[str, Any]] = {}

    @classmethod
    def load(cls, store: Store) -> Graph:
        g = cls()
        for nid, pid, kind, _ordinal, number, title in store.iter_tree():
            g.add_node(nid, pid, kind, title, number)
        for src, dst, ty, note in store.iter_edges():
            g.add_edge(src, dst, ty, note)
        for d in store.iter_documents():
            g.docs[d["id"]] = d
        return g

    # ----------------------------------------------------------------- dựng

    def add_node(
        self, nid: str, parent: str | None, kind: str, title: str, number: str | None = None
    ) -> None:
        self.parent[nid] = parent
        self.kind[nid] = kind
        self.title[nid] = title
        self.number[nid] = number
        self._children[parent].append(nid)  # iter_tree trả theo rowid: con theo đúng thứ tự

    def add_edge(self, src: str, dst: str, ty: str, note: dict[str, Any] | None = None) -> None:
        e = Edge(src, dst, ty, note or {})
        self.out[src].append(e)
        self.inn[dst].append(e)

    # ----------------------------------------------------------------- cây

    def children(self, node_id: str | None) -> list[str]:
        return list(self._children.get(node_id, ()))

    def ancestors(self, node_id: str) -> list[str]:
        """Tổ tiên từ gốc xuống, không gồm chính nút (dùng làm breadcrumb)."""
        out: list[str] = []
        seen = {node_id}
        p = self.parent.get(node_id)
        while p and p not in seen:
            out.append(p)
            seen.add(p)
            p = self.parent.get(p)
        return out[::-1]

    def topic_of(self, node_id: str) -> str | None:
        anc = self.ancestors(node_id)
        return anc[0] if anc else (node_id if self.kind.get(node_id) == "chu_de" else None)

    def subject_of(self, node_id: str) -> str | None:
        for a in [*self.ancestors(node_id), node_id]:
            if self.kind.get(a) == "de_muc":
                return a
        return None

    # ----------------------------------------------------------------- cạnh

    def related(
        self, node_id: str, types: Iterable[str] | None = None, depth: int = 1
    ) -> list[Related]:
        """Các nút nối với node_id qua cạnh (cả hai chiều), BFS tới độ sâu `depth`."""
        allowed = set(types) if types else None
        seen = {node_id}
        out: list[Related] = []
        queue: deque[tuple[str, int]] = deque([(node_id, 0)])
        while queue:
            cur, d = queue.popleft()
            if d >= depth:
                continue
            for e, other, huong in [(e, e.dst, "ra") for e in self.out.get(cur, ())] + [
                (e, e.src, "vao") for e in self.inn.get(cur, ())
            ]:
                if allowed is not None and e.type not in allowed:
                    continue
                if other in seen:
                    continue
                seen.add(other)
                out.append(Related(other, e.type, huong, d + 1, e.note))
                queue.append((other, d + 1))
        return out

    def sources(self, dieu_id: str) -> list[tuple[str, dict[str, Any]]]:
        """Văn bản nguồn của điều (cạnh NGUON): văn bản gốc trước, rồi văn bản tác động."""
        es = [e for e in self.out.get(dieu_id, ()) if e.type == "NGUON"]
        es.sort(key=lambda e: e.note.get("vai_tro") != "goc")
        return [(e.dst, e.note) for e in es]

    def amended_by(self, doc_id: str) -> list[Edge]:
        """Văn bản sửa đổi, thay thế, bãi bỏ, hướng dẫn doc_id."""
        return [e for e in self.inn.get(doc_id, ()) if e.type in DOC_TYPES]

    def amends(self, doc_id: str) -> list[Edge]:
        return [e for e in self.out.get(doc_id, ()) if e.type in DOC_TYPES]

    # ----------------------------------------------------------------- lỗi thời

    def is_stale(self, dieu_id: str) -> Stale:
        srcs = self.sources(dieu_id)
        known = {d for d, _ in srcs}
        st = Stale()
        for doc_id, note in srcs:
            if note.get("vai_tro") != "goc":
                continue
            doc = self.docs.get(doc_id, {})
            status = doc.get("tinh_trang") or ""
            if status.startswith("Hết hiệu lực"):
                st.ly_do.append({"loai": "tinh_trang", "van_ban": doc_id, "tinh_trang": status})
            for e in self.amended_by(doc_id):
                if e.type == "HUONG_DAN" or e.src in known:
                    continue
                if e.note.get("nguon") not in VBPL_RULES:
                    continue
                if not _affects_article(e.note.get("ngu_canh") or "", doc, note.get("dieu")):
                    continue
                newer = self.docs.get(e.src, {})
                st.ly_do.append(
                    {
                        "loai": e.type,
                        "van_ban": e.src,
                        "so_hieu": newer.get("so_hieu"),
                        "van_ban_goc": doc_id,
                    }
                )
        if st.ly_do:
            st.co_the_loi_thoi = True
            strong = any(r["loai"] in STRONG_TYPES or r["loai"] == "tinh_trang" for r in st.ly_do)
            st.muc = "manh" if strong else "yeu"
        return st


_PARTIAL_RE = re.compile(r"Điều\s+(\d+[a-zđ]?)", re.I)


def _affects_article(context: str, doc: dict[str, Any], article: str | None) -> bool:
    """Quan hệ chỉ nhắm vài điều ("bãi bỏ Điều 2 Nghị định X") thì chỉ ảnh hưởng các điều đó.
    Không xác định được thì coi là ảnh hưởng cả văn bản."""
    so_hieu = doc.get("so_hieu")
    if not context or not so_hieu or not article:
        return True
    flat = " ".join(context.split())
    i = flat.replace(" ", "").find(so_hieu.replace(" ", ""))
    if i < 0:
        return True
    # Vị trí tương ứng trong chuỗi có khoảng trắng: đếm lại ký tự không phải khoảng trắng.
    pos, seen = len(flat), 0
    for j, ch in enumerate(flat):
        if seen == i:
            pos = j
            break
        if not ch.isspace():
            seen += 1
    before = flat[max(0, pos - 90) : pos]
    # Chỉ xét đoạn ngay trước số hiệu, sau ranh giới vế gần nhất.
    cut = max(before.rfind(";"), before.rfind(":"), before.rfind(". "))
    before = before[cut + 1 :]
    arts = _PARTIAL_RE.findall(before)
    return not arts or article in arts
