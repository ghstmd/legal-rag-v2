"""engine/graph.py: cây, cạnh, BFS, cờ lỗi thời. Đối chiếu với recursive CTE trên SQLite."""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

from engine.graph import Graph, _affects_article
from engine.store import Store


@pytest.fixture(scope="module")
def graph(fixture_db: Path) -> Graph:
    return Graph.load(Store(fixture_db))


def test_children_in_order(graph: Graph):
    assert graph.children(None) == ["cd:1", "cd:2"]
    assert graph.children("dm:s1") == ["ch:s1:1", "ch:s1:2", "ch:s1:3"]
    assert graph.children("ch:s1:2") == ["dieu:r03", "dieu:r04", "dieu:r05"]


def test_ancestors_match_recursive_cte(graph: Graph, fixture_db: Path):
    con = sqlite3.connect(fixture_db)
    for nid in graph.kind:
        rows = con.execute(
            """
            WITH RECURSIVE up(id, parent_id, d) AS (
              SELECT id, parent_id, 0 FROM nodes WHERE id = ?
              UNION ALL
              SELECT n.id, n.parent_id, up.d + 1 FROM nodes n JOIN up ON n.id = up.parent_id
            ) SELECT id FROM up WHERE d > 0 ORDER BY d DESC
            """,
            (nid,),
        ).fetchall()
        assert graph.ancestors(nid) == [r[0] for r in rows]
    assert graph.topic_of("dieu:r10") == "cd:2"
    assert graph.subject_of("dieu:r04") == "dm:s1"


def test_related_bfs(graph: Graph):
    one = graph.related("dieu:r01", ["LIEN_QUAN"])
    assert {r.id for r in one} == {"dieu:r02", "dieu:r04", "dieu:r08", "vb:800"}
    assert all(r.depth == 1 for r in one)
    two = graph.related("dieu:r01", ["LIEN_QUAN"], depth=2)
    assert {r.id for r in two} >= {r.id for r in one}
    # Không lặp: không có nút nào xuất hiện hai lần, không có chính nó.
    ids = [r.id for r in two]
    assert len(ids) == len(set(ids)) and "dieu:r01" not in ids
    # Chiều vào: r02 được r01 và r08 trỏ tới.
    assert {r.id for r in graph.related("dieu:r02", ["LIEN_QUAN"]) if r.huong == "vao"} == {
        "dieu:r01",
        "dieu:r08",
    }


def test_sources_and_amendments(graph: Graph):
    assert [d for d, _ in graph.sources("dieu:r02")] == ["vb:100", "vb:200"]
    assert graph.sources("dieu:r02")[0][1]["vai_tro"] == "goc"
    by = {(e.src, e.type) for e in graph.amended_by("vb:100")}
    assert by == {("vb:200", "SUA_DOI"), ("vb:1100", "THAY_THE")}
    assert {(e.dst, e.type) for e in graph.amends("vb:1100")} == {
        ("vb:100", "THAY_THE"),
        ("vb:501", "BAI_BO"),
    }


def test_is_stale(graph: Graph):
    st = graph.is_stale("dieu:r01")  # Luật 10/2020 bị Luật 30/2024 thay thế (điều khoản hiệu lực)
    assert st.co_the_loi_thoi and st.muc == "manh"
    assert [r["van_ban"] for r in st.ly_do] == ["vb:1100"]
    assert graph.is_stale("dieu:r04").muc == "manh"  # Nghị quyết 11/2020 hết hiệu lực
    assert graph.is_stale("dieu:r03").co_the_loi_thoi  # Thông tư 05/2021 bị bãi bỏ (trích yếu)
    # Văn bản 13/2019 không bị tác động; SUA_DOI lấy từ ghi chú pháp điển không tính.
    assert not graph.is_stale("dieu:r07").co_the_loi_thoi
    assert not graph.is_stale("dieu:r10").co_the_loi_thoi  # không có ghi chú nguồn nối được


def test_affects_article():
    doc = {"so_hieu": "20/2006/NĐ-CP"}
    ctx = "3. Nghị định này bãi bỏ Điều 22 Nghị định số 20/2006/NĐ-CP ngày 20 tháng 02 năm 2006"
    assert _affects_article(ctx, doc, "22")
    assert not _affects_article(ctx, doc, "5")
    whole = "Thông tư này thay thế Nghị định số 20/2006/NĐ-CP ngày 20 tháng 02"
    assert _affects_article(whole, doc, "5")
    assert _affects_article("", doc, "5")
