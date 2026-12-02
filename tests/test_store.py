"""engine/store.py: đọc legal.db, ghi logs.db."""

from __future__ import annotations

from pathlib import Path

import pytest

from engine.store import LogStore, Store


@pytest.fixture(scope="module")
def store(fixture_db: Path) -> Store:
    return Store(fixture_db)


def test_missing_db(tmp_path: Path):
    with pytest.raises(FileNotFoundError, match="make build"):
        Store(tmp_path / "khong_co.db")


def test_node_and_nodes(store: Store):
    n = store.node("dieu:r02")
    assert n is not None and n["title"] == "Điều 1.1.LQ.2. Giải thích từ ngữ"
    assert store.node("dieu:khong_co") is None
    assert [x["id"] for x in store.nodes(["dieu:r03", "x", "dieu:r01"])] == ["dieu:r03", "dieu:r01"]


def test_children_and_summary(store: Store):
    assert [c["id"] for c in store.children(None)] == ["cd:1", "cd:2"]
    subs = store.children("cd:1")
    assert [(c["id"], c["so_con"]) for c in subs] == [("dm:s1", 3), ("dm:s2", 3)]
    assert subs[0]["summary"].startswith("Quy định về giao kết")
    assert "Từ khóa: hợp đồng" in subs[0]["summary"]
    # Tóm tắt chỉ nạp cho đề mục và chương.
    assert store.node("dieu:r01")["summary"] is None


def test_documents(store: Store):
    d = store.document("vb:100")
    assert d["so_hieu"] == "10/2020/QH14" and d["do_dai"] > 0
    assert [x["id"] for x in store.documents_by_key("10/2020/QH14")] == ["vb:100"]
    assert "Hợp đồng thử nghiệm" in store.document_text("vb:100")
    assert store.document("vb:999") is None


def test_meta(store: Store):
    assert {"schema_version", "hf_revision_phapdien", "hf_revision_vbpl"} <= store.meta().keys()


def test_logstore(tmp_path: Path):
    logs = LogStore(tmp_path / "logs.db")
    logs.add_usage("2026-07-21", "gemini", "m", 10, 2)
    logs.add_usage("2026-07-21", "gemini", "m", 5, 1)
    assert logs.usage("2026-07-21") == {"m": 2}
    assert logs.usage("2026-07-22") == {}
    logs.add_usage("2026-07-22", "gemini", "m2", 7, 1)
    assert logs.usage_rows(["2026-07-21", "2026-07-22"]) == [
        ("2026-07-22", "gemini", "m2", 1, 7, 1),
        ("2026-07-21", "gemini", "m", 2, 15, 3),
    ]
    assert logs.usage_rows([]) == []
    assert logs.cache_get("k") is None
    logs.cache_put("k", "v")
    assert logs.cache_get("k") == "v"
    logs.close()
