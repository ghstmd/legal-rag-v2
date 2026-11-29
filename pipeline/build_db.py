"""Dựng data/legal.db từ parquet đã tải và xuất báo cáo build.

Phần pháp điển: bảng nodes (chủ đề > đề mục > chương > điều), fts_dieu, fts_dieu_kd và cạnh
LIEN_QUAN giữa các điều, lấy từ related_note_text.

Phần vbpl (bộ thuvienphapluat-vn-vbpl): bảng documents (chỉ văn bản mà pháp điển nhắc tới và văn
bản sửa đổi, thay thế, bãi bỏ chúng), fts_van_ban, cạnh NGUON (điều → văn bản), LIEN_QUAN (điều →
điều của văn bản gốc) và SUA_DOI, THAY_THE, BAI_BO, HUONG_DAN giữa các văn bản. Xem ingest/vbpl.py.

    python -m pipeline.build_db                    # dùng config.toml
    python -m pipeline.build_db --out /tmp/x.db    # ghi ra chỗ khác

Ghi vào <out>.part rồi mới thay <out>, chỉ khi mọi kiểm tra đạt. Không đạt thì giữ DB cũ,
vẫn ghi báo cáo và thoát mã 1. Không VACUUM: VACUUM có thể đánh lại rowid của nodes, làm
fts_dieu (external content theo rowid) trỏ sai.
"""

from __future__ import annotations

import argparse
import json
import os
import sqlite3
import subprocess
import sys
import tomllib
from collections import Counter
from dataclasses import asdict, dataclass, replace
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any

from engine.search import bo_dau
from ingest.download import DEFAULT_CONFIG, MANIFEST, ROOT, hf_dir_from_config, load_datasets
from ingest.phapdien import (
    RESOLVED,
    DieuIndex,
    Node,
    PhapdienError,
    PhapdienTables,
    build_nodes,
    dieu_node_id,
    load_tables,
    parse_related_note,
    resolve,
)
from ingest.vbpl import Document, link_documents, shard_files

SCHEMA_VERSION = "2"
UNRESOLVED = ("khong_tim_thay", "mo_ho", "chuong_muc", "khong_phan_tich")
DEFAULT_REPORT_DIR = ROOT / "eval" / "reports"

SCHEMA = """
-- Cây pháp điển: chủ đề > đề mục > chương (nút dựng từ chapter_title) > điều
CREATE TABLE nodes (
  -- id: 'cd:12', 'dm:<subject_id>', 'ch:<subject_id>:<n>', 'dieu:<record_id>'
  id            TEXT PRIMARY KEY,
  parent_id     TEXT REFERENCES nodes(id),
  kind          TEXT NOT NULL CHECK (kind IN ('chu_de','de_muc','chuong','dieu')),
  ordinal       INTEGER NOT NULL,   -- thứ tự trong nút cha, từ 1
  number        TEXT,               -- số chủ đề/đề mục, số La Mã của chương, article_id của điều
  title         TEXT NOT NULL,
  content       TEXT,               -- chỉ có ở nút điều
  source_note   TEXT,               -- ghi chú nguồn gốc (luật, nghị định, thông tư)
  related_note  TEXT,               -- ghi chú điều có nội dung liên quan, nguyên văn
  summary       TEXT,               -- tóm tắt sinh offline cho đề mục và chương
  source_url    TEXT,               -- trang pháp điển, đã kèm anchor của điều
  path          TEXT NOT NULL       -- 'Chủ đề > Đề mục > Chương > Điều'
);
CREATE INDEX nodes_parent ON nodes(parent_id, ordinal);
CREATE INDEX nodes_kind_number ON nodes(kind, number);

-- Cạnh của graph
CREATE TABLE edges (
  src   TEXT NOT NULL,
  dst   TEXT NOT NULL,
  type  TEXT NOT NULL CHECK (type IN
        ('NGUON','LIEN_QUAN','SUA_DOI','THAY_THE','BAI_BO','HUONG_DAN')),
  note  TEXT,
  PRIMARY KEY (src, dst, type)
);
CREATE INDEX edges_dst ON edges(dst, type);

CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT);

-- Văn bản gốc lấy từ bộ thuvienphapluat-vn-vbpl trên HF (chỉ các văn bản pháp điển nhắc tới
-- và các văn bản sửa đổi, thay thế, bãi bỏ chúng). Nguồn là thuvienphapluat.vn.
CREATE TABLE documents (
  id             TEXT PRIMARY KEY,   -- 'vb:<id trên thuvienphapluat>'
  so_hieu        TEXT,               -- như dòng "Số:" của văn bản
  so_hieu_khoa   TEXT,               -- khóa so khớp: chữ hoa, Đ → D, bỏ khoảng trắng
  loai           TEXT,
  co_quan        TEXT,
  title          TEXT NOT NULL,      -- trích yếu tách từ phần đầu toàn văn
  ngay_ban_hanh  TEXT,               -- ISO
  ngay_hieu_luc  TEXT,               -- ISO, hiếm khi có
  tinh_trang     TEXT,               -- chỉ khoảng 3,5% bộ dữ liệu có
  noi_dung_md    TEXT,               -- toàn văn, có thể rỗng
  url            TEXT                -- trang thuvienphapluat.vn
);
CREATE INDEX documents_so_hieu ON documents(so_hieu_khoa);

-- Toàn văn văn bản gốc, cho tool doc_van_ban
CREATE VIRTUAL TABLE fts_van_ban USING fts5(
  title, noi_dung_md,
  content='documents', content_rowid='rowid',
  tokenize = 'unicode61 remove_diacritics 0'
);

-- Nguồn nội dung của fts_dieu: chỉ các nút điều. Trỏ thẳng vào nodes thì fts_dieu sẽ
-- "thấy" cả chủ đề, đề mục, chương khi quét bảng, rebuild hay integrity-check.
CREATE VIEW nodes_dieu AS
  SELECT rowid AS rid, id, title, content, path FROM nodes WHERE kind = 'dieu';

-- Tìm kiếm toàn văn, giữ dấu thanh điệu. fts_dieu.rowid = nodes.rowid.
CREATE VIRTUAL TABLE fts_dieu USING fts5(
  title, content, path,
  content='nodes_dieu', content_rowid='rid',
  tokenize = 'unicode61 remove_diacritics 0'
);

-- Bản không dấu cho người gõ không dấu: văn bản đã qua bo_dau() (cả đ → d)
CREATE VIRTUAL TABLE fts_dieu_kd USING fts5(
  node_id UNINDEXED, title, content,
  tokenize = 'unicode61 remove_diacritics 2'
);
"""

NODE_COLUMNS = (
    "id",
    "parent_id",
    "kind",
    "ordinal",
    "number",
    "title",
    "content",
    "source_note",
    "related_note",
    "summary",
    "source_url",
    "path",
)

DOCUMENT_COLUMNS = (
    "id",
    "so_hieu",
    "so_hieu_khoa",
    "loai",
    "co_quan",
    "title",
    "ngay_ban_hanh",
    "ngay_hieu_luc",
    "tinh_trang",
    "noi_dung_md",
    "url",
)


@dataclass(frozen=True)
class Expect:
    chu_de: int | None = None
    de_muc: int | None = None
    dieu: int | None = None
    ty_le_nguon_toi_thieu: float | None = None  # tỷ lệ ghi chú nguồn nối được tới văn bản


@dataclass(frozen=True)
class Check:
    ten: str
    mong_doi: Any
    thuc_te: Any
    so_sanh: str = "=="  # == | >=

    @property
    def dat(self) -> bool:
        if self.so_sanh == ">=":
            return self.thuc_te >= self.mong_doi
        return self.mong_doi == self.thuc_te


# --------------------------------------------------------------------------- kiểm tra dữ liệu


def data_checks(t: PhapdienTables, nodes: list[Node], expect: Expect) -> list[Check]:
    kinds = Counter(n.kind for n in nodes)
    checks = [
        Check(f"so_{k}", v, kinds[k])
        for k, v in (("chu_de", expect.chu_de), ("de_muc", expect.de_muc), ("dieu", expect.dieu))
        if v is not None
    ]
    tree = {r["node_id"]: r for r in t.tree_nodes}
    subject_parent = {r["node_id"]: r["parent_id"] for r in t.tree_nodes if r["kind"] == "subject"}
    record_ids = Counter(d["record_id"] for d in t.documents)
    checks += [
        Check("record_id_trung", 0, sum(1 for c in record_ids.values() if c > 1)),
        Check(
            "dieu_co_de_muc_ngoai_cay",
            0,
            sum(1 for d in t.documents if d["subject_id"] not in subject_parent),
        ),
        Check(
            "dieu_lech_chu_de",
            0,
            sum(
                1
                for d in t.documents
                if d["subject_id"] in subject_parent
                and subject_parent[d["subject_id"]] != d["topic_id"]
            ),
        ),
        Check(
            "de_muc_lech_bang_subjects",
            [],
            sorted({r["subject_id"] for r in t.subjects} ^ set(subject_parent)),
        ),
        Check(
            "de_muc_co_cha_khong_phai_chu_de",
            0,
            sum(1 for p in subject_parent.values() if p not in tree or tree[p]["kind"] != "topic"),
        ),
    ]
    return checks


def data_notes(t: PhapdienTables, nodes: list[Node]) -> dict[str, Any]:
    """Các điểm đáng chú ý của dữ liệu, ghi vào báo cáo để người đọc khỏi phải dò lại."""
    topics = [r for r in t.tree_nodes if r["kind"] == "topic"]
    n_subjects = sum(1 for r in t.tree_nodes if r["kind"] == "subject")
    onto = {r["topic_id"] for r in t.ontology_topics}
    subj_per_topic = Counter(r["parent_id"] for r in t.tree_nodes if r["kind"] == "subject")
    dieu_per_topic = Counter(d["topic_id"] for d in t.documents)
    missing = [
        {
            "topic_id": r["node_id"],
            "number": r["number"],
            "title": r["title"],
            "so_de_muc": subj_per_topic[r["node_id"]],
            "so_dieu": dieu_per_topic[r["node_id"]],
        }
        for r in sorted(topics, key=lambda r: r["number"])
        if r["node_id"] not in onto
    ]
    giai_thich = (
        f"tree_nodes có {len(t.tree_nodes)} nút = {len(topics)} chủ đề + {n_subjects} đề mục. "
        f"ontology_topics có {len(t.ontology_topics)} dòng."
    )
    if missing:
        names = ", ".join(f'{m["number"]} "{m["title"]}"' for m in missing)
        giai_thich += (
            f" Chủ đề thiếu trong ontology_topics: {names}. Các chủ đề này vẫn có đề mục và điều "
            "trong tree_nodes, subjects và documents, nên vẫn được nạp."
        )

    by_article: dict[str, list[dict[str, Any]]] = {}
    for d in t.documents:
        by_article.setdefault(d["article_id"], []).append(d)
    dup = {k: v for k, v in by_article.items() if len(v) > 1}
    return {
        "tree_nodes": len(t.tree_nodes),
        "ontology_topics": len(t.ontology_topics),
        "chu_de_thieu_trong_ontology": missing,
        "giai_thich_so_nut_cay": giai_thich,
        "article_id_trung": {
            "so_khoa": len(dup),
            "so_dong": sum(len(v) for v in dup.values()),
            "so_khoa_trung_trong_cung_de_muc": sum(
                1 for v in dup.values() if len({d["subject_id"] for d in v}) < len(v)
            ),
        },
        "dieu_khong_co_chuong": sum(
            1 for d in t.documents if not (d.get("chapter_title") or "").strip()
        ),
        "dieu_rong_noi_dung": sum(
            1 for d in t.documents if not (d.get("content_text") or "").strip()
        ),
    }


# --------------------------------------------------------------------------- LIEN_QUAN


@dataclass(frozen=True)
class Edge:
    src: str
    dst: str
    type: str
    note: str | None


@dataclass
class RelatedResult:
    edges: list[Edge]
    summary: dict[str, Any]
    unresolved: list[dict[str, Any]]  # mục không phân giải được, giữ nguyên văn
    external: list[tuple[str, str]]  # (record_id, mục trỏ tới điều của văn bản gốc)


def related_edges(t: PhapdienTables) -> RelatedResult:
    """Cạnh LIEN_QUAN giữa các điều pháp điển, thống kê và các mục còn lại."""
    index = DieuIndex(t.documents)
    external: list[tuple[str, str]] = []
    edges: dict[tuple[str, str], Edge] = {}
    stats: Counter[str] = Counter()
    unresolved: list[dict[str, Any]] = []
    for d in t.documents:
        text = (d.get("related_note_text") or "").strip()
        if not text:
            continue
        stats["ghi_chu"] += 1
        note = parse_related_note(text)
        if note is None:
            stats["khong_phan_tich"] += 1
            unresolved.append({"src": d["record_id"], "ly_do": "sai_khung", "muc": text})
            continue
        stats[f"pham_vi_{note.pham_vi}"] += 1
        src = index.by_record[d["record_id"]]
        for item in note.items:
            stats["muc"] += 1
            if item.kind == "ngoai_phap_dien":
                stats["ngoai_phap_dien"] += 1
                external.append((src.record_id, item.raw))
                continue
            if item.kind == "rong":
                stats["muc_rong"] += 1
                continue
            if item.kind in ("chuong_muc", "khong_phan_tich"):
                stats[item.kind] += 1
                unresolved.append({"src": src.record_id, "ly_do": item.kind, "muc": item.raw})
                continue
            r = resolve(item, src, index)
            stats[r.status] += 1
            if r.title_mismatch:
                stats["tieu_de_lech"] += 1
            if r.status in ("khong_tim_thay", "mo_ho"):
                entry: dict[str, Any] = {"src": src.record_id, "ly_do": r.status, "muc": item.raw}
                if r.candidates:
                    entry["ung_vien"] = list(r.candidates)
                unresolved.append(entry)
            elif r.dst is not None:
                key = (dieu_node_id(src.record_id), dieu_node_id(r.dst))
                if key not in edges:
                    info = {"cach": r.status, "pham_vi": note.pham_vi}
                    if r.title_mismatch:
                        info["tieu_de_lech"] = True
                    edges[key] = Edge(*key, "LIEN_QUAN", json.dumps(info, ensure_ascii=False))
                else:
                    stats["canh_trung"] += 1

    summary = {
        "ghi_chu": stats["ghi_chu"],
        "ghi_chu_theo_pham_vi": {
            k.removeprefix("pham_vi_"): v
            for k, v in sorted(stats.items())
            if k.startswith("pham_vi_")
        },
        "muc": stats["muc"],
        "phan_giai": {k: stats[k] for k in RESOLVED},
        "tu_tham_chieu": stats["tu_tham_chieu"],
        "canh_trung": stats["canh_trung"],
        "ngoai_phap_dien": stats["ngoai_phap_dien"],
        "muc_rong": stats["muc_rong"],
        "tieu_de_lech": stats["tieu_de_lech"],
        "khong_phan_giai": {
            "tong": sum(stats[k] for k in UNRESOLVED),
            **{k: stats[k] for k in UNRESOLVED},
        },
        "ghi_chu_giai_thich": (
            "ngoai_phap_dien: mục trỏ tới điều của văn bản gốc, không phải điều pháp điển; "
            "phần vbpl nối chúng thành LIEN_QUAN điều → văn bản (xem vbpl.lien_quan_van_ban). "
            "muc_rong: mảnh vụn như 'của', ';' trong dữ liệu gốc. "
            "tieu_de_lech: số hiệu duy nhất nhưng tên trong ghi chú khác tên điều; vẫn nối cạnh, "
            "note có cờ tieu_de_lech. khong_phan_giai: khong_tim_thay (số hiệu không có trong "
            "documents), mo_ho (còn nhiều ứng viên sau khi lọc theo tên, đề mục, chủ đề), "
            "chuong_muc (trỏ tới cả chương/mục/phần), khong_phan_tich (mục hoặc cả ghi chú "
            "sai khung)."
        ),
    }
    return RelatedResult(list(edges.values()), summary, unresolved, external)


# --------------------------------------------------------------------------- tóm tắt nút


def load_summaries(path: Path | None, nodes: list[Node]) -> dict[str, Any]:
    """Nạp data/summaries.jsonl (pipeline/summarize_nodes.py) vào nodes.summary.

    Chỉ cho đề mục và chương. Tóm tắt chỉ để điều hướng, không phải căn cứ trả lời. Gán thẳng
    vào các Node (dataclass frozen nên thay bằng bản sao)."""
    stats: dict[str, Any] = {"nap": 0, "khong_co_nut": 0, "file": str(path) if path else None}
    if path is None or not path.exists():
        return stats
    by_id: dict[str, str] = {}
    models: Counter[str] = Counter()
    for line in path.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        row = json.loads(line)
        text = row["tom_tat"]
        if row.get("tu_khoa"):
            text += " Từ khóa: " + ", ".join(row["tu_khoa"]) + "."
        by_id[row["id"]] = text
        models[row.get("model") or "?"] += 1
    index = {n.id: i for i, n in enumerate(nodes)}
    for nid, text in by_id.items():
        i = index.get(nid)
        if i is None or nodes[i].kind not in ("de_muc", "chuong"):
            stats["khong_co_nut"] += 1
            continue
        nodes[i] = replace(nodes[i], summary=text)
        stats["nap"] += 1
    stats["model"] = dict(models)
    return stats


# --------------------------------------------------------------------------- ghi DB


def _git_commit() -> str:
    try:
        out = subprocess.run(
            ["git", "rev-parse", "HEAD"], cwd=ROOT, capture_output=True, text=True, check=True
        )
        return out.stdout.strip()
    except (OSError, subprocess.CalledProcessError):
        return ""


def write_db(
    path: Path,
    nodes: list[Node],
    edges: list[Edge],
    meta: dict[str, str],
    documents: list[Document] | None = None,
) -> None:
    if path.exists():
        path.unlink()
    path.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(path)
    try:
        con.execute("PRAGMA journal_mode = OFF")
        con.execute("PRAGMA synchronous = OFF")
        con.executescript(SCHEMA)
        placeholders = ", ".join("?" * len(NODE_COLUMNS))
        con.executemany(
            f"INSERT INTO nodes ({', '.join(NODE_COLUMNS)}) VALUES ({placeholders})",
            ([getattr(n, c) for c in NODE_COLUMNS] for n in nodes),
        )
        placeholders = ", ".join("?" * len(DOCUMENT_COLUMNS))
        con.executemany(
            f"INSERT INTO documents ({', '.join(DOCUMENT_COLUMNS)}) VALUES ({placeholders})",
            ([getattr(d, c) for c in DOCUMENT_COLUMNS] for d in documents or ()),
        )
        con.execute(
            "INSERT INTO fts_van_ban (rowid, title, noi_dung_md) "
            "SELECT rowid, title, noi_dung_md FROM documents"
        )
        con.executemany(
            "INSERT INTO edges (src, dst, type, note) VALUES (?, ?, ?, ?)",
            ((e.src, e.dst, e.type, e.note) for e in edges),
        )
        con.execute(
            "INSERT INTO fts_dieu (rowid, title, content, path) "
            "SELECT rid, title, content, path FROM nodes_dieu"
        )
        con.executemany(
            "INSERT INTO fts_dieu_kd (node_id, title, content) VALUES (?, ?, ?)",
            ((n.id, bo_dau(n.title), bo_dau(n.content or "")) for n in nodes if n.kind == "dieu"),
        )
        con.execute("INSERT INTO fts_dieu (fts_dieu) VALUES ('optimize')")
        con.execute("INSERT INTO fts_dieu_kd (fts_dieu_kd) VALUES ('optimize')")
        # So chỉ mục với nội dung trong nodes_dieu; lệch thì sqlite báo lỗi và build dừng.
        con.execute("INSERT INTO fts_dieu (fts_dieu, rank) VALUES ('integrity-check', 1)")
        con.execute("INSERT INTO fts_van_ban (fts_van_ban) VALUES ('optimize')")
        con.execute("INSERT INTO fts_van_ban (fts_van_ban, rank) VALUES ('integrity-check', 1)")
        con.executemany("INSERT INTO meta (key, value) VALUES (?, ?)", sorted(meta.items()))
        con.commit()
        con.execute("ANALYZE")
        con.commit()
    finally:
        con.close()


# --------------------------------------------------------------------------- build


def build(
    hf_root: Path,
    revision: str,
    out: Path,
    report_dir: Path,
    expect: Expect,
    today: date | None = None,
    log=print,
    vbpl_revision: str | None = None,
    summaries_path: Path | None = None,
    embed_cache: Path | None = None,
    embed_model: str | None = None,
) -> tuple[bool, Path]:
    """Dựng DB và ghi báo cáo. Trả về (mọi kiểm tra đạt, đường dẫn báo cáo).

    vbpl_revision None thì bỏ phần vbpl (chỉ dựng cây pháp điển)."""
    today = today or date.today()
    t = load_tables(hf_root, revision)
    log(f"đọc {len(t.documents)} điều, {len(t.tree_nodes)} nút cây từ {hf_root / revision}")
    nodes = build_nodes(t)
    summaries = load_summaries(summaries_path, nodes)
    if summaries_path is not None:
        log(f"tóm tắt nút: {summaries['nap']} nút từ {summaries_path}")
    rel = related_edges(t)
    edges = list(rel.edges)
    checks = data_checks(t, nodes, expect)

    vbpl_report: dict[str, Any] | None = None
    vbpl_unresolved: list[dict[str, Any]] = []
    documents: list[Document] = []
    if vbpl_revision is not None:
        files = shard_files(_vbpl_dir(hf_root, vbpl_revision))
        links = link_documents(t.documents, rel.external, files, log=log)
        documents = links.documents
        edges += [
            Edge(e.src, e.dst, e.type, json.dumps(e.note, ensure_ascii=False)) for e in links.edges
        ]
        vbpl_report = links.report
        vbpl_unresolved = links.unresolved
        if expect.ty_le_nguon_toi_thieu is not None:
            ratio = links.report["ghi_chu_nguon"]["ty_le_noi_duoc"]
            checks.append(
                Check("ty_le_ghi_chu_nguon_noi_duoc", expect.ty_le_nguon_toi_thieu, ratio, ">=")
            )
    ok = all(c.dat for c in checks)

    built_at = datetime.now(UTC).isoformat(timespec="seconds")
    commit = _git_commit()
    meta = {
        "schema_version": SCHEMA_VERSION,
        "hf_revision_phapdien": revision,
        "build_commit": commit,
        "built_at": built_at,
    }
    if vbpl_revision is not None:
        meta["hf_revision_vbpl"] = vbpl_revision
    part = out.with_name(out.name + ".part")
    write_db(part, nodes, edges, meta, documents)
    vec: dict[str, Any] | None = None
    if embed_cache is not None and embed_model and embed_cache.exists():
        from engine.vectors import write_vectors

        vec = write_vectors(part, embed_cache, embed_model)
        log(f"vector: {vec['co_vector']}/{vec['so_dieu']} điều từ {embed_cache}")
    if ok:
        os.replace(part, out)

    kinds = Counter(n.kind for n in nodes)
    edge_types = Counter(e.type for e in edges)
    report = {
        "built_at": built_at,
        "build_commit": commit,
        "schema_version": SCHEMA_VERSION,
        "hf_revision_phapdien": revision,
        "hf_revision_vbpl": vbpl_revision,
        "db": str(out if ok else part),
        "dat": ok,
        "so_nut": {
            **{k: kinds[k] for k in ("chu_de", "de_muc", "chuong", "dieu")},
            "tong": len(nodes),
        },
        "so_van_ban": len(documents),
        "so_canh": {**dict(sorted(edge_types.items())), "tong": len(edges)},
        "kiem_tra": [{**asdict(c), "dat": c.dat} for c in checks],
        "du_lieu": data_notes(t, nodes),
        "lien_quan": rel.summary,
        "khong_phan_giai_chi_tiet": rel.unresolved,
    }
    report["tom_tat_nut"] = {k: v for k, v in summaries.items() if k != "map"}
    report["vector"] = vec  # None: chưa có bộ đệm embedding (make embed)
    if vbpl_report is not None:
        report["vbpl"] = vbpl_report
        report["vbpl_khong_phan_giai"] = vbpl_unresolved
    report_dir.mkdir(parents=True, exist_ok=True)
    report_path = report_dir / f"build-{today.isoformat()}.json"
    report_path.write_text(
        json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )

    log(
        f"nút: {report['so_nut']}; cạnh: {report['so_canh']}; "
        f"tham chiếu không phân giải được: {rel.summary['khong_phan_giai']['tong']}"
    )
    if vbpl_report is not None:
        g = vbpl_report["ghi_chu_nguon"]
        log(
            f"văn bản: {len(documents)}; ghi chú nguồn nối được {g['noi_duoc']}/{g['tong']} "
            f"({g['ty_le_noi_duoc']:.1%})"
        )
    for c in checks:
        log(
            f"  {'đạt ' if c.dat else 'LỖI '} {c.ten}: mong đợi {c.so_sanh} {c.mong_doi}, "
            f"thực tế {c.thuc_te}"
        )
    log(f"báo cáo: {report_path}")
    if ok:
        log(f"DB: {out}")
    else:
        log(f"kiểm tra không đạt: giữ nguyên {out}, bản dựng dở ở {part}")
    return ok, report_path


def _vbpl_dir(hf_root: Path, revision: str) -> Path:
    rev_dir = hf_root / revision
    manifest = rev_dir / MANIFEST
    if not manifest.exists():
        raise PhapdienError(f"không có {manifest}; chạy `make ingest` trước")
    got = json.loads(manifest.read_text(encoding="utf-8")).get("revision")
    if got != revision:
        raise PhapdienError(f"{manifest}: revision {got!r} khác revision trong config {revision!r}")
    return rev_dir / "documents"


def _expect_from_config(cfg: dict[str, Any]) -> Expect:
    e = cfg.get("build", {}).get("phapdien", {})
    v = cfg.get("build", {}).get("vbpl", {})
    return Expect(
        chu_de=e.get("expect_chu_de"),
        de_muc=e.get("expect_de_muc"),
        dieu=e.get("expect_dieu"),
        ty_le_nguon_toi_thieu=v.get("min_ty_le_ghi_chu_nguon"),
    )


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawTextHelpFormatter)
    ap.add_argument("--config", type=Path, default=DEFAULT_CONFIG)
    ap.add_argument("--hf-dir", type=Path, help="mặc định paths.hf_dir trong config")
    ap.add_argument("--out", type=Path, help="mặc định paths.legal_db trong config")
    ap.add_argument("--report-dir", type=Path, default=DEFAULT_REPORT_DIR)
    ap.add_argument("--no-vbpl", action="store_true", help="bỏ phần vbpl, chỉ dựng cây pháp điển")
    ap.add_argument("--summaries", type=Path, default=ROOT / "data" / "summaries.jsonl")
    ap.add_argument("--embed-cache", type=Path, default=ROOT / "data" / "embeddings.db")
    args = ap.parse_args(argv)

    with args.config.open("rb") as f:
        cfg = tomllib.load(f)
    ds = {d.key: d for d in load_datasets(args.config)}
    if "phapdien" not in ds:
        print("config không có [datasets.phapdien]", file=sys.stderr)
        return 2
    out = args.out or Path(cfg.get("paths", {}).get("legal_db", "data/legal.db"))
    if not out.is_absolute():
        out = ROOT / out
    hf_root = args.hf_dir or hf_dir_from_config(args.config)
    vbpl_rev = ds["vbpl"].revision if "vbpl" in ds and not args.no_vbpl else None
    try:
        ok, _ = build(
            hf_root,
            ds["phapdien"].revision,
            out,
            args.report_dir,
            _expect_from_config(cfg),
            vbpl_revision=vbpl_rev,
            summaries_path=args.summaries,
            embed_cache=args.embed_cache,
            embed_model=cfg.get("embed", {}).get("model") or None,
        )
    except (PhapdienError, FileNotFoundError) as e:
        print(f"LỖI: {e}", file=sys.stderr)
        return 2
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
