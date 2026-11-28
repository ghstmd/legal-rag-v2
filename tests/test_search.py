"""engine/search.py: dựng truy vấn và tìm trên fixture."""

from __future__ import annotations

from pathlib import Path

import pytest

from engine.graph import Graph
from engine.search import bo_dau, build_query, has_diacritics, search, search_documents
from engine.store import Store


@pytest.fixture(scope="module")
def store(fixture_db: Path) -> Store:
    return Store(fixture_db)


def test_build_query_drops_question_phrases():
    q = build_query("Cho tôi hỏi hợp đồng lao động là gì vậy?")
    assert q is not None and not q.khong_dau
    assert '"hợp đồng"' in q.fts and '"lao động"' in q.fts
    assert "hỏi" not in q.terms and "là gì" not in q.terms and "vậy" not in q.terms


def test_build_query_synonyms_and_no_diacritics():
    q = build_query("Bị đuổi việc có được bồi thường không?")
    assert "sa thải" in q.terms
    kd = build_query("bi duoi viec co duoc boi thuong khong")
    assert kd.khong_dau and "sa thai" in kd.terms
    assert build_query("là gì vậy?") is None


def test_has_diacritics():
    assert has_diacritics("hợp đồng") and not has_diacritics("hop dong")
    assert bo_dau("Đất đai") == "dat dai"


def test_search_with_and_without_diacritics(store: Store):
    hits = search(store, "hợp đồng là sự thỏa thuận", limit=5)
    assert hits[0].id == "dieu:r02"
    assert "«" in hits[0].snippet
    kd = search(store, "hop dong la su thoa thuan", limit=5)
    assert kd[0].id == "dieu:r02"
    assert "thỏa thuận" in kd[0].snippet  # đoạn trích lấy từ nội dung có dấu


def test_search_stale_flags(store: Store):
    g = Graph.load(store)
    hits = {h.id: h for h in search(store, "phạm vi điều chỉnh", limit=10, graph=g)}
    assert hits["dieu:r01"].loi_thoi["muc"] == "manh"
    assert hits["dieu:r01"].to_dict()["loi_thoi"]["co_the_loi_thoi"]


def test_search_documents(store: Store):
    found = search_documents(store, "hợp đồng thử nghiệm")
    assert found[0]["id"] == "vb:100"
