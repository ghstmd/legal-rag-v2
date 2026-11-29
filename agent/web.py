"""Tìm trên web cho tool tra_cuu_web. Dữ liệu dừng ở ngày chốt, nên đây là cách duy nhất để biết
thay đổi sau đó. Chỉ dùng khi dữ liệu có sẵn không có câu trả lời.

Model chính là Gemini thì dùng Grounding with Google Search; còn lại dùng Tavily (1.000 credit
miễn phí mỗi tháng). Ưu tiên tên miền nhà nước. Mọi kết quả là dữ liệu chưa kiểm chứng.
"""

from __future__ import annotations

import os
from datetime import datetime
from typing import Any
from urllib.parse import urlparse

import httpx

from engine.store import LogStore

DEFAULT_DOMAINS = ("vbpl.vn", "phapluat.gov.vn", "chinhphu.vn", "moj.gov.vn", "quochoi.vn")


def _has_gemini_key() -> bool:
    from agent.llm import gemini_keys

    return bool(gemini_keys())


class WebSearchError(Exception):
    pass


class WebSearch:
    def __init__(
        self,
        cfg: dict[str, Any],
        gemini: Any | None = None,
        logs: LogStore | None = None,
    ):
        w = cfg.get("web", {})
        self.provider = w.get("provider", "auto")  # auto | gemini | tavily | tat
        self.domains = tuple(w.get("domains", DEFAULT_DOMAINS))
        self.tavily_monthly_limit = int(w.get("tavily_monthly_limit", 1000))
        self.gemini = gemini
        self.logs = logs

    def _which(self) -> str:
        if self.provider == "tat":
            raise WebSearchError("tìm web đang tắt trong config")
        if self.provider in ("gemini", "auto") and self.gemini is not None and _has_gemini_key():
            return "gemini"
        if self.provider in ("tavily", "auto") and os.environ.get("TAVILY_API_KEY"):
            return "tavily"
        raise WebSearchError("không có dịch vụ tìm web (thiếu GEMINI_API_KEY hoặc TAVILY_API_KEY)")

    def search(self, query: str, domains: list[str] | None = None) -> dict[str, Any]:
        from agent.llm import LLMError

        domains = list(domains or self.domains)
        which = self._which()
        if which == "gemini":
            q = f"{query} (ưu tiên nguồn: {', '.join(domains)})"
            try:
                r = self.gemini.grounded_search(q)
            except LLMError as e:
                # Grounding có hạn mức riêng; hết thì dùng Tavily nếu có khóa.
                if self.provider == "auto" and os.environ.get("TAVILY_API_KEY"):
                    return self._tavily(query, domains)
                raise WebSearchError(f"tìm web qua Gemini lỗi: {str(e)[:200]}") from e
            if self.logs is not None:
                from agent.llm import pacific_day

                self.logs.add_usage(
                    pacific_day(),
                    "gemini",
                    f"{self.gemini.model}+search",
                    r["tokens_in"],
                    r["tokens_out"],
                )
            results = r["ket_qua"]
            results.sort(key=lambda x: not _in_domains(x.get("url"), domains))
            return {"nguon": "gemini_grounding", "tom_tat": r["tom_tat"], "ket_qua": results[:6]}
        return self._tavily(query, domains)

    def _tavily(self, query: str, domains: list[str]) -> dict[str, Any]:
        month = datetime.now().strftime("%Y-%m")
        if self.logs is not None:
            used = self.logs.usage(month, "tavily").get("search", 0)
            if used >= self.tavily_monthly_limit:
                raise WebSearchError(
                    f"đã dùng hết {self.tavily_monthly_limit} credit Tavily tháng này"
                )
        r = httpx.post(
            "https://api.tavily.com/search",
            json={
                "api_key": os.environ["TAVILY_API_KEY"],
                "query": query,
                "include_domains": domains,
                "max_results": 5,
                "search_depth": "basic",
            },
            timeout=30.0,
        )
        if r.status_code >= 400:
            raise WebSearchError(f"Tavily HTTP {r.status_code}: {r.text[:200]}")
        if self.logs is not None:
            self.logs.add_usage(month, "tavily", "search", 0, 0)
        data = r.json()
        return {
            "nguon": "tavily",
            "ket_qua": [
                {
                    "url": x.get("url"),
                    "tieu_de": x.get("title"),
                    "doan_trich": (x.get("content") or "")[:600],
                    "ngay": x.get("published_date"),
                }
                for x in data.get("results") or []
            ],
        }


def _in_domains(url: str | None, domains: list[str]) -> bool:
    host = urlparse(url or "").hostname or ""
    return any(host == d or host.endswith("." + d) for d in domains)
