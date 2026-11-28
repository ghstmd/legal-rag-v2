"""agent/web.py: chọn dịch vụ tìm web, Tavily (giả), hạn mức tháng, lọc tên miền."""

from __future__ import annotations

from pathlib import Path

import httpx
import pytest

from agent.llm import _gemini_schema
from agent.web import WebSearch, WebSearchError, _in_domains
from engine.store import LogStore


def test_choose_provider(monkeypatch):
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.delenv("TAVILY_API_KEY", raising=False)
    with pytest.raises(WebSearchError, match="không có dịch vụ"):
        WebSearch({}).search("x")
    with pytest.raises(WebSearchError, match="đang tắt"):
        WebSearch({"web": {"provider": "tat"}}).search("x")


def test_tavily_and_monthly_limit(monkeypatch, tmp_path: Path):
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.setenv("TAVILY_API_KEY", "k")
    sent = {}

    def fake_post(url, json, timeout):
        sent.update(json)
        return httpx.Response(
            200,
            json={
                "results": [
                    {
                        "url": "https://vbpl.vn/a",
                        "title": "A",
                        "content": "nội dung",
                        "published_date": "2026-08-01",
                    }
                ]
            },
            request=httpx.Request("POST", url),
        )

    monkeypatch.setattr("agent.web.httpx.post", fake_post)
    logs = LogStore(tmp_path / "logs.db")
    web = WebSearch({"web": {"tavily_monthly_limit": 1}}, logs=logs)
    r = web.search("luật mới")
    assert r["nguon"] == "tavily" and r["ket_qua"][0]["ngay"] == "2026-08-01"
    assert "vbpl.vn" in sent["include_domains"]
    with pytest.raises(WebSearchError, match="hết 1 credit"):
        web.search("lần hai")


def test_domains_and_schema():
    assert _in_domains("https://www.chinhphu.vn/x", ["chinhphu.vn"])
    assert not _in_domains("https://example.com", ["chinhphu.vn"])
    s = _gemini_schema(
        {
            "type": "object",
            "properties": {"a": {"type": "array", "items": {"type": "string"}}},
            "required": [],
            "additionalProperties": False,
        }
    )
    assert s == {
        "type": "object",
        "properties": {"a": {"type": "array", "items": {"type": "string"}}},
    }
