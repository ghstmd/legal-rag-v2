"""engine/vectors.py, pipeline/embed_nodes.py, xếp lại theo nghĩa trong tim_kiem (embedding giả)."""

from __future__ import annotations

import shutil
import sqlite3
from pathlib import Path

import pytest

from agent.llm import LLMError
from agent.policies import AgentConfig, Budget
from agent.tools import AgentState, ToolContext, run_tool
from engine import vectors
from engine.graph import Graph
from engine.search import rerank_hits, search
from engine.store import Store
from pipeline.embed_nodes import embed_db

WORDS = ("hợp đồng", "thỏa thuận", "phạm vi", "điều chỉnh", "đất đai")


class FakeEmbed:
    """Vector theo số lần xuất hiện vài cụm từ: đủ để thứ tự xếp lại đoán trước được."""

    model = "gia"

    def __init__(self):
        self.calls = 0

    def __call__(self, texts: list[str]) -> list[list[float]]:
        self.calls += 1
        return [[t.lower().count(w) + 0.01 * (i + 1) for i, w in enumerate(WORDS)] for t in texts]


def test_pack_roundtrip():
    v = [3.0, -4.0, 0.0, 0.5]
    f16 = vectors.unpack(vectors.pack(v))
    i8 = vectors.unpack_i8(vectors.pack_i8(v))
    n = vectors.normalize(v)
    assert all(abs(a - b) < 1e-3 for a, b in zip(f16, n, strict=True))
    assert all(abs(a - b) < 1e-2 for a, b in zip(i8, n, strict=True))
    assert len(vectors.pack_i8([0.1] * 1024)) == 1028


def test_rerank_order_and_missing():
    vecs = {"a": (1.0, 0.0), "b": (0.0, 1.0)}
    assert vectors.rerank([0.1, 0.9], ["a", "c", "b"], vecs) == ["b", "a", "c"]


@pytest.fixture
def vec_db(fixture_db: Path, tmp_path: Path) -> Path:
    db = tmp_path / "legal.db"
    shutil.copy(fixture_db, db)
    return db


def test_embed_db_cache_and_resume(vec_db: Path, tmp_path: Path):
    cache = tmp_path / "emb.db"
    emb = FakeEmbed()
    out = embed_db(vec_db, cache, "gia", emb, batch=2, log=lambda *_: None)
    assert out["moi"] > 0 and out["co_vector"] == out["so_dieu"]
    calls = emb.calls
    again = embed_db(vec_db, cache, "gia", emb, log=lambda *_: None)
    assert again["moi"] == 0 and emb.calls == calls  # bộ đệm theo mã băm: không gọi lại
    con = sqlite3.connect(vec_db)
    meta = dict(con.execute("SELECT key, value FROM meta"))
    assert meta["embed_model"] == "gia"
    assert con.execute("SELECT count(*) FROM vec_dieu").fetchone()[0] == out["so_dieu"]


def test_rerank_hits_uses_vectors_and_falls_back(vec_db: Path, tmp_path: Path):
    embed_db(vec_db, tmp_path / "emb.db", "gia", FakeEmbed(), log=lambda *_: None)
    store = Store(vec_db)
    hits = search(store, "phạm vi điều chỉnh hợp đồng", limit=10)
    assert len(hits) >= 2 and hits[0].id != "dieu:r02"  # FTS không xếp r02 đầu
    q = "thỏa thuận hợp đồng"
    ranked, used = rerank_hits(store, q, hits, FakeEmbed(), "gia")
    assert used and sorted(h.id for h in ranked) == sorted(h.id for h in hits)
    assert ranked[0].id == "dieu:r02"  # điều nói về hợp đồng, thỏa thuận lên đầu
    # sai model, embedding lỗi, legal.db không có vector: giữ thứ tự FTS
    assert rerank_hits(store, q, hits, FakeEmbed(), "khac") == (hits, False)

    def broken(texts):
        raise LLMError("Ollama không chạy")

    assert rerank_hits(store, q, hits, broken, None) == (hits, False)


def test_rerank_hits_without_vectors(fixture_db: Path):
    store = Store(fixture_db)
    hits = search(store, "hợp đồng", limit=5)
    assert rerank_hits(store, "hợp đồng", hits, FakeEmbed(), None) == (hits, False)


def test_tim_kiem_reranks_with_embedder(vec_db: Path, tmp_path: Path):
    embed_db(vec_db, tmp_path / "emb.db", "gia", FakeEmbed(), log=lambda *_: None)
    store = Store(vec_db)
    graph = Graph.load(store)
    cfg = AgentConfig(doc_kem=0, xep_lai_top=50)
    emb = FakeEmbed()
    ctx = ToolContext(store, graph, cfg, AgentState(Budget.from_config(cfg)), embed=emb)
    res, _ = run_tool(ctx, "tim_kiem", {"query": "thỏa thuận hợp đồng", "so_luong": 2})
    assert emb.calls == 1 and len(res["ket_qua"]) == 2
    assert res["ket_qua"][0]["id"] == "dieu:r02"


def test_build_loads_vectors_from_cache(vec_db: Path, tmp_path: Path):
    from datetime import date

    from pipeline.build_db import Expect, build
    from tests.conftest import REVISION, write_fake_phapdien

    cache = tmp_path / "emb.db"
    embed_db(vec_db, cache, "gia", FakeEmbed(), log=lambda *_: None)
    out = tmp_path / "moi.db"
    root = write_fake_phapdien(tmp_path / "hf")
    kw = {"today": date(2026, 7, 21), "log": lambda *_: None}
    ok, report = build(
        root, REVISION, out, tmp_path / "r", Expect(), embed_cache=cache, embed_model="gia", **kw
    )
    assert ok
    con = sqlite3.connect(out)
    n = con.execute("SELECT count(*) FROM nodes WHERE kind = 'dieu'").fetchone()[0]
    assert con.execute("SELECT count(*) FROM vec_dieu").fetchone()[0] == n
    import json

    assert json.loads(report.read_text(encoding="utf-8"))["vector"]["co_vector"] == n


def test_query_embedder_backs_off_after_error(monkeypatch):
    import httpx

    from agent.llm import OllamaEmbedder, Unavailable

    clock = [100.0]
    monkeypatch.setattr("agent.llm.time.monotonic", lambda: clock[0])
    calls = []

    def handler(req):
        calls.append(1)
        return httpx.Response(500, text="lỗi")

    e = OllamaEmbedder("m", retry_after=60)
    e.client = httpx.Client(base_url="http://x", transport=httpx.MockTransport(handler))
    assert e.last_ok is None
    with pytest.raises(LLMError):
        e(["a"])
    assert not e.available and e.last_ok is False
    with pytest.raises(Unavailable, match="tạm bỏ qua"):
        e(["a"])
    assert len(calls) == 1 and e.so_loi == 2  # trong 60 s không gọi lại Ollama
    clock[0] += 61
    with pytest.raises(LLMError):
        e(["a"])
    assert len(calls) == 2


def test_get_embedder_query_settings():
    from agent.llm import get_embedder

    cfg = {"embed": {"model": "bge-m3", "timeout": 120, "timeout_tim": 3, "bo_qua_sau_loi": 30}}
    q, batch = get_embedder(cfg, query=True), get_embedder(cfg)
    assert q.client.timeout.read == 3 and q.retry_after == 30
    assert batch.client.timeout.read == 120 and batch.retry_after == 0
    assert get_embedder({"embed": {"model": ""}}) is None
