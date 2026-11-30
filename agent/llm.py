"""Mọi lời gọi LLM đi qua đây: Gemini (mặc định, gói miễn phí), Claude, Ollama. Đổi bằng
config.toml.

Định dạng tin nhắn chung (độc lập nhà cung cấp):
    {"role": "system" | "user", "content": str}
    {"role": "assistant", "content": str, "tool_calls": [{"id", "name", "args"}], "_raw": ...}
    {"role": "tool", "tool_call_id": str, "name": str, "content": str}

`_raw` giữ nguyên phần trả về của nhà cung cấp để gửi lại đúng như cũ (Gemini cần
thoughtSignature khi gọi hàm). Gói miễn phí của Gemini có hạn mức theo ngày (reset nửa đêm giờ
Thái Bình Dương): mỗi lượt gọi được đếm trong logs.db, chạm hạn mức thì báo QuotaExceeded và
FallbackLLM chuyển sang model dự phòng.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import threading
import time
from collections.abc import Callable, Iterable
from dataclasses import asdict, dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, Protocol
from zoneinfo import ZoneInfo

import httpx

from engine.store import LogStore

PACIFIC = ZoneInfo("America/Los_Angeles")
ROOT = Path(__file__).resolve().parent.parent


class LLMError(Exception):
    pass


class QuotaExceeded(LLMError):
    """Hết hạn mức trong ngày: bỏ model này tới hết ngày."""


class Unavailable(LLMError):
    """Quá tải (5xx) hoặc lỗi mạng sau khi đã thử lại: chỉ bỏ qua model cho lượt gọi này."""


class KeyInvalid(LLMError):
    """Khóa bị từ chối (401/403, hoặc 400 API_KEY_INVALID): bỏ khóa này tới hết phiên."""


@dataclass(frozen=True)
class ToolSpec:
    name: str
    description: str
    parameters: dict[str, Any]  # JSON Schema dạng object


@dataclass(frozen=True)
class ToolCall:
    id: str
    name: str
    args: dict[str, Any]


@dataclass
class LLMResponse:
    text: str = ""
    tool_calls: list[ToolCall] = field(default_factory=list)
    tokens_in: int = 0
    tokens_out: int = 0
    provider: str = ""
    model: str = ""
    raw: Any = None
    cached: bool = False
    key: str = ""  # nhãn khóa API đã dùng (Gemini có nhiều khóa), không phải khóa

    def as_message(self) -> dict[str, Any]:
        """Tin nhắn assistant để nối vào hội thoại."""
        return {
            "role": "assistant",
            "content": self.text,
            "tool_calls": [asdict(c) for c in self.tool_calls],
            "_raw": self.raw,
            "_provider": self.provider,
            "_model": self.model,
            "_key": self.key,
        }


class LLM(Protocol):
    provider: str
    model: str

    def call(
        self,
        messages: list[dict[str, Any]],
        tools: list[ToolSpec] | None = None,
        json_mode: bool = False,
        temperature: float = 0.0,
        max_tokens: int = 4096,
    ) -> LLMResponse: ...


def pacific_day(now: datetime | None = None) -> str:
    return (now or datetime.now(PACIFIC)).astimezone(PACIFIC).date().isoformat()


def load_dotenv(path: Path = ROOT / ".env") -> None:
    if not path.exists():
        return
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            k, v = line.split("=", 1)
            if v.strip():
                os.environ.setdefault(k.strip(), v.strip().strip('"').strip("'"))


MAX_RATE_WAIT = 90.0  # giây; chờ lâu hơn thì coi như hết lượt
_rate_wait = threading.local()


def rate_wait_seconds() -> float:
    """Tổng số giây luồng hiện tại đã chờ vì giới hạn lượt theo phút (429).

    Agent lấy hiệu hai lần đọc để tách thời gian chờ khỏi độ trễ xử lý.
    """
    return getattr(_rate_wait, "total", 0.0)


def rate_limit_wait(r: httpx.Response) -> float | None:
    """Số giây cần chờ nếu 429 chỉ là giới hạn theo phút; None nếu hết hạn mức ngày.

    Gemini trả QuotaFailure (quotaId có "PerDay" khi hết lượt trong ngày) và RetryInfo.retryDelay.
    Claude và các bên khác: dùng header retry-after nếu có.
    """
    try:
        details = r.json().get("error", {}).get("details", [])
    except ValueError:
        details = []
    delay: float | None = None
    for d in details:
        kind = d.get("@type", "")
        if kind.endswith("QuotaFailure"):
            if any("PerDay" in v.get("quotaId", "") for v in d.get("violations", [])):
                return None
        elif kind.endswith("RetryInfo"):
            m = re.match(r"([\d.]+)s", d.get("retryDelay", ""))
            if m:
                delay = float(m.group(1))
    if delay is None and r.headers.get("retry-after", "").replace(".", "").isdigit():
        delay = float(r.headers["retry-after"])
    if delay is None:
        delay = 20.0  # không rõ: chờ một lúc, quá rate_retries lần thì coi như hết lượt
    return None if delay > MAX_RATE_WAIT else delay


def quota_ids(r: httpx.Response) -> list[str]:
    """Các quotaId trong lỗi 429 của Gemini (ví dụ GenerateRequestsPerDayPerProjectPerModel-…).

    Chữ "PerModel" cho biết hạn mức tính riêng từng model (chuỗi dự phòng Gemini mới có ích).
    """
    try:
        details = r.json().get("error", {}).get("details", [])
    except ValueError:
        return []
    return [
        v.get("quotaId", "")
        for d in details
        if d.get("@type", "").endswith("QuotaFailure")
        for v in d.get("violations", [])
        if v.get("quotaId")
    ]


def _post(
    client: httpx.Client, url: str, retries: int = 3, rate_retries: int = 6, **kw: Any
) -> dict[str, Any]:
    """POST có thử lại khi lỗi mạng hoặc 5xx; 429 theo phút thì chờ rồi gọi lại.

    429 do hết hạn mức ngày (hoặc chờ quá lâu) thì báo QuotaExceeded.
    """
    delay = 2.0
    attempt = 0
    waited = 0
    while attempt < retries:
        try:
            r = client.post(url, **kw)
        except httpx.TransportError as e:
            if attempt == retries - 1:
                raise Unavailable(f"lỗi mạng: {e}") from e
            time.sleep(delay)
            delay *= 2
            attempt += 1
            continue
        if r.status_code == 429:
            wait = rate_limit_wait(r)
            if wait is None or waited >= rate_retries:
                ids = ", ".join(dict.fromkeys(quota_ids(r))) or "không rõ quotaId"
                raise QuotaExceeded(f"nhà cung cấp báo hết hạn mức (429; {ids}): {r.text[:200]}")
            waited += 1
            time.sleep(wait + 1.0)
            _rate_wait.total = rate_wait_seconds() + wait + 1.0
            continue
        if r.status_code >= 500 and attempt < retries - 1:
            time.sleep(delay)
            delay *= 2
            attempt += 1
            continue
        if r.status_code >= 500:
            raise Unavailable(f"HTTP {r.status_code}: {r.text[:300]}")
        if r.status_code in (401, 403) or (r.status_code == 400 and "API_KEY_INVALID" in r.text):
            raise KeyInvalid(f"khóa bị từ chối (HTTP {r.status_code}): {r.text[:300]}")
        if r.status_code >= 400:
            raise LLMError(f"HTTP {r.status_code}: {r.text[:500]}")
        return r.json()
    raise LLMError("hết số lần thử")


def _tool_result_payload(content: str) -> Any:
    try:
        return json.loads(content)
    except (json.JSONDecodeError, TypeError):
        return content


# --------------------------------------------------------------------------- Gemini


def _gemini_schema(schema: dict[str, Any]) -> dict[str, Any]:
    """Gemini nhận một tập con của OpenAPI schema: bỏ `required` rỗng và `additionalProperties`."""
    out: dict[str, Any] = {}
    for k, v in schema.items():
        if k == "additionalProperties" or (k == "required" and not v):
            continue
        if k == "properties":
            out[k] = {name: _gemini_schema(p) for name, p in v.items()}
        elif k == "items" and isinstance(v, dict):
            out[k] = _gemini_schema(v)
        else:
            out[k] = v
    return out


# Giá trị Gemini chấp nhận thay cho thoughtSignature khi lời gọi hàm không do chính model đó sinh.
FOREIGN_SIGNATURE = "skip_thought_signature_validator"


_KEY_VAR_RE = re.compile(r"^GEMINI_API_KEY(?:_(\d+))?$")


def gemini_keys() -> list[tuple[str, str]]:
    """Các khóa Gemini trong môi trường, theo thứ tự: (nhãn, khóa).

    GEMINI_API_KEY có nhãn "" (giữ tên đếm lượt cũ), GEMINI_API_KEY_2 có nhãn "k2", … Nhãn theo
    tên biến nên đổi thứ tự trong .env không làm lệch bộ đếm. Khóa trùng nhau chỉ lấy một lần.
    """
    found: list[tuple[int, str, str]] = []
    for name, value in os.environ.items():
        m = _KEY_VAR_RE.match(name)
        if m and value.strip():
            n = int(m.group(1) or 1)
            found.append((n, "" if m.group(1) is None else f"k{n}", value.strip()))
    out: list[tuple[str, str]] = []
    seen: set[str] = set()
    for _, label, key in sorted(found):
        if key not in seen:
            seen.add(key)
            out.append((label, key))
    return out


class GeminiLLM:
    provider = "gemini"
    BASE = "https://generativelanguage.googleapis.com/v1beta"

    def __init__(
        self, model: str, api_key: str | None = None, timeout: float = 120.0, key_label: str = ""
    ):
        self.model = model
        self.key_label = key_label
        self.api_key = api_key or os.environ.get("GEMINI_API_KEY", "")
        if not self.api_key:
            raise LLMError("thiếu GEMINI_API_KEY trong .env")
        self.client = httpx.Client(timeout=timeout, headers={"x-goog-api-key": self.api_key})

    @staticmethod
    def convert(
        messages: list[dict[str, Any]], model: str | None = None, key: str | None = None
    ) -> tuple[str | None, list[dict[str, Any]]]:
        """Đổi hội thoại sang contents của Gemini.

        Phần gốc (_raw, có thoughtSignature) chỉ gửi lại cho đúng model và đúng khóa API đã sinh
        ra nó: chữ ký gắn với model (và có thể với dự án của khóa). Lượt do model hoặc khóa khác
        sinh (khi chuyển sang dự phòng) thì dựng lại, với chữ ký giả mà Gemini chấp nhận cho lời
        gọi hàm không do nó sinh ra.
        """
        system = None
        contents: list[dict[str, Any]] = []
        for m in messages:
            role = m["role"]
            if role == "system":
                system = (system + "\n\n" if system else "") + m["content"]
            elif role == "user":
                contents.append({"role": "user", "parts": [{"text": m["content"]}]})
            elif role == "assistant":
                same = (model is None or m.get("_model") in (None, model)) and (
                    key is None or m.get("_key", "") == key
                )
                if m.get("_provider") == "gemini" and m.get("_raw") and same:
                    parts = m["_raw"]
                else:
                    parts = [{"text": m["content"]}] if m.get("content") else []
                    parts += [
                        {
                            "functionCall": {"name": c["name"], "args": c["args"]},
                            "thoughtSignature": FOREIGN_SIGNATURE,
                        }
                        for c in m.get("tool_calls") or []
                    ]
                contents.append({"role": "model", "parts": parts or [{"text": ""}]})
            elif role == "tool":
                part = {
                    "functionResponse": {
                        "name": m["name"],
                        "response": {"ket_qua": _tool_result_payload(m["content"])},
                    }
                }
                # Các kết quả tool liền nhau gộp vào một lượt.
                if contents and contents[-1].get("_tools"):
                    contents[-1]["parts"].append(part)
                else:
                    contents.append({"role": "user", "parts": [part], "_tools": True})
        for c in contents:
            c.pop("_tools", None)
        return system, contents

    def call(
        self,
        messages: list[dict[str, Any]],
        tools: list[ToolSpec] | None = None,
        json_mode: bool = False,
        temperature: float = 0.0,
        max_tokens: int = 4096,
    ) -> LLMResponse:
        system, contents = self.convert(messages, self.model, self.key_label)
        body: dict[str, Any] = {
            "contents": contents,
            "generationConfig": {"temperature": temperature, "maxOutputTokens": max_tokens},
        }
        if system:
            body["systemInstruction"] = {"parts": [{"text": system}]}
        if tools:
            body["tools"] = [
                {
                    "functionDeclarations": [
                        {
                            "name": t.name,
                            "description": t.description,
                            "parameters": _gemini_schema(t.parameters),
                        }
                        for t in tools
                    ]
                }
            ]
        elif json_mode:
            body["generationConfig"]["responseMimeType"] = "application/json"
        data = _post(self.client, f"{self.BASE}/models/{self.model}:generateContent", json=body)
        cands = data.get("candidates") or []
        if not cands:
            raise LLMError(f"Gemini không trả ứng viên: {json.dumps(data)[:300]}")
        parts = (cands[0].get("content") or {}).get("parts") or []
        text = "".join(p.get("text", "") for p in parts if not p.get("thought"))
        calls = [
            ToolCall(f"call_{i}", p["functionCall"]["name"], p["functionCall"].get("args") or {})
            for i, p in enumerate(parts)
            if "functionCall" in p
        ]
        usage = data.get("usageMetadata") or {}
        return LLMResponse(
            text=text,
            tool_calls=calls,
            tokens_in=int(usage.get("promptTokenCount") or 0),
            tokens_out=int(usage.get("candidatesTokenCount") or 0)
            + int(usage.get("thoughtsTokenCount") or 0),
            provider=self.provider,
            model=self.model,
            raw=parts,
            key=self.key_label,
        )

    def grounded_search(self, query: str) -> dict[str, Any]:
        """Grounding with Google Search: trả lời ngắn kèm danh sách nguồn."""
        body = {
            "contents": [{"role": "user", "parts": [{"text": query}]}],
            "tools": [{"google_search": {}}],
            "generationConfig": {"temperature": 0.0},
        }
        data = _post(self.client, f"{self.BASE}/models/{self.model}:generateContent", json=body)
        cand = (data.get("candidates") or [{}])[0]
        text = "".join(p.get("text", "") for p in (cand.get("content") or {}).get("parts") or [])
        chunks = (cand.get("groundingMetadata") or {}).get("groundingChunks") or []
        results = [
            {"url": c["web"].get("uri"), "tieu_de": c["web"].get("title"), "ngay": None}
            for c in chunks
            if c.get("web")
        ]
        usage = data.get("usageMetadata") or {}
        return {
            "tom_tat": text,
            "ket_qua": results,
            "tokens_in": int(usage.get("promptTokenCount") or 0),
            "tokens_out": int(usage.get("candidatesTokenCount") or 0),
        }


# --------------------------------------------------------------------------- Claude


class ClaudeLLM:
    provider = "claude"
    URL = "https://api.anthropic.com/v1/messages"

    def __init__(self, model: str, api_key: str | None = None, timeout: float = 120.0):
        self.model = model
        key = api_key or os.environ.get("ANTHROPIC_API_KEY", "")
        if not key:
            raise LLMError("thiếu ANTHROPIC_API_KEY trong .env")
        self.client = httpx.Client(
            timeout=timeout,
            headers={"x-api-key": key, "anthropic-version": "2023-06-01"},
        )

    @staticmethod
    def convert(messages: list[dict[str, Any]]) -> tuple[str | None, list[dict[str, Any]]]:
        system = None
        out: list[dict[str, Any]] = []
        for m in messages:
            role = m["role"]
            if role == "system":
                system = (system + "\n\n" if system else "") + m["content"]
            elif role == "user":
                out.append({"role": "user", "content": [{"type": "text", "text": m["content"]}]})
            elif role == "assistant":
                if m.get("_provider") == "claude" and m.get("_raw"):
                    blocks = m["_raw"]
                else:
                    blocks = [{"type": "text", "text": m["content"]}] if m.get("content") else []
                    blocks += [
                        {"type": "tool_use", "id": c["id"], "name": c["name"], "input": c["args"]}
                        for c in m.get("tool_calls") or []
                    ]
                out.append({"role": "assistant", "content": blocks})
            elif role == "tool":
                block = {
                    "type": "tool_result",
                    "tool_use_id": m["tool_call_id"],
                    "content": m["content"],
                }
                if (
                    out
                    and out[-1]["role"] == "user"
                    and out[-1]["content"][0]["type"] == "tool_result"
                ):
                    out[-1]["content"].append(block)
                else:
                    out.append({"role": "user", "content": [block]})
        return system, out

    def call(
        self,
        messages: list[dict[str, Any]],
        tools: list[ToolSpec] | None = None,
        json_mode: bool = False,
        temperature: float = 0.0,
        max_tokens: int = 4096,
    ) -> LLMResponse:
        system, msgs = self.convert(messages)
        body: dict[str, Any] = {
            "model": self.model,
            "max_tokens": max_tokens,
            "temperature": temperature,
            "messages": msgs,
        }
        if system:
            # Phần hệ thống (gồm danh sách chủ đề) ổn định giữa các câu: đánh dấu để cache.
            body["system"] = [
                {"type": "text", "text": system, "cache_control": {"type": "ephemeral"}}
            ]
        if tools:
            body["tools"] = [
                {"name": t.name, "description": t.description, "input_schema": t.parameters}
                for t in tools
            ]
        data = _post(self.client, self.URL, json=body)
        blocks = data.get("content") or []
        text = "".join(b.get("text", "") for b in blocks if b.get("type") == "text")
        calls = [
            ToolCall(b["id"], b["name"], b.get("input") or {})
            for b in blocks
            if b.get("type") == "tool_use"
        ]
        usage = data.get("usage") or {}
        return LLMResponse(
            text=text,
            tool_calls=calls,
            tokens_in=int(usage.get("input_tokens") or 0)
            + int(usage.get("cache_read_input_tokens") or 0)
            + int(usage.get("cache_creation_input_tokens") or 0),
            tokens_out=int(usage.get("output_tokens") or 0),
            provider=self.provider,
            model=self.model,
            raw=blocks,
        )


# --------------------------------------------------------------------------- Ollama


class OllamaLLM:
    provider = "ollama"

    def __init__(
        self, model: str, host: str | None = None, num_ctx: int = 16384, timeout: float = 300.0
    ):
        self.model = model
        self.num_ctx = num_ctx
        self.client = httpx.Client(
            base_url=host or os.environ.get("OLLAMA_HOST", "http://localhost:11434"),
            timeout=timeout,
        )

    @staticmethod
    def convert(messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
        out = []
        for m in messages:
            if m["role"] == "assistant":
                out.append(
                    {
                        "role": "assistant",
                        "content": m.get("content") or "",
                        "tool_calls": [
                            {"function": {"name": c["name"], "arguments": c["args"]}}
                            for c in m.get("tool_calls") or []
                        ],
                    }
                )
            elif m["role"] == "tool":
                out.append({"role": "tool", "content": m["content"], "tool_name": m["name"]})
            else:
                out.append({"role": m["role"], "content": m["content"]})
        return out

    def call(
        self,
        messages: list[dict[str, Any]],
        tools: list[ToolSpec] | None = None,
        json_mode: bool = False,
        temperature: float = 0.0,
        max_tokens: int = 4096,
    ) -> LLMResponse:
        body: dict[str, Any] = {
            "model": self.model,
            "messages": self.convert(messages),
            "stream": False,
            "options": {
                "temperature": temperature,
                "num_ctx": self.num_ctx,
                "num_predict": max_tokens,
            },
        }
        if tools:
            body["tools"] = [
                {
                    "type": "function",
                    "function": {
                        "name": t.name,
                        "description": t.description,
                        "parameters": t.parameters,
                    },
                }
                for t in tools
            ]
        elif json_mode:
            body["format"] = "json"
        data = _post(self.client, "/api/chat", json=body)
        msg = data.get("message") or {}
        calls = []
        for i, c in enumerate(msg.get("tool_calls") or []):
            fn = c.get("function") or {}
            args = fn.get("arguments") or {}
            if isinstance(args, str):
                args = _tool_result_payload(args) if args else {}
            calls.append(
                ToolCall(f"call_{i}", fn.get("name", ""), args if isinstance(args, dict) else {})
            )
        return LLMResponse(
            text=msg.get("content") or "",
            tool_calls=calls,
            tokens_in=int(data.get("prompt_eval_count") or 0),
            tokens_out=int(data.get("eval_count") or 0),
            provider=self.provider,
            model=self.model,
            raw=None,
        )


# --------------------------------------------------------------------------- giả lập cho test


class FakeLLM:
    """LLM giả: lần lượt trả các phản hồi cho sẵn, hoặc gọi hàm `fn(messages, tools)`."""

    provider = "fake"

    def __init__(
        self,
        responses: Iterable[LLMResponse] | None = None,
        fn: Callable[[list[dict[str, Any]], list[ToolSpec] | None], LLMResponse] | None = None,
        model: str = "fake-1",
    ):
        self.model = model
        self._responses = list(responses or [])
        self._fn = fn
        self.calls: list[list[dict[str, Any]]] = []

    def call(
        self,
        messages: list[dict[str, Any]],
        tools: list[ToolSpec] | None = None,
        json_mode: bool = False,
        temperature: float = 0.0,
        max_tokens: int = 4096,
    ) -> LLMResponse:
        self.calls.append([dict(m) for m in messages])
        if self._fn is not None:
            r = self._fn(messages, tools)
        elif self._responses:
            r = self._responses.pop(0)
        else:
            raise LLMError("FakeLLM hết phản hồi cho sẵn")
        r.provider, r.model = self.provider, self.model
        return r


# --------------------------------------------------------------------------- đếm lượt, cache, dự p


def usage_name(model: str, key_label: str = "") -> str:
    return f"{model}#{key_label}" if key_label else model


class TrackedLLM:
    """Đếm lượt gọi theo ngày (giờ Thái Bình Dương) và chặn khi chạm hạn mức."""

    def __init__(self, inner: LLM, logs: LogStore | None, daily_limit: int | None = None):
        self.inner = inner
        self.logs = logs
        self.daily_limit = daily_limit
        self.provider = inner.provider
        self.model = inner.model
        self.key_label = getattr(inner, "key_label", "")
        # Tên đếm lượt: model, kèm nhãn khóa nếu không phải khóa đầu ("gemini-…#k2").
        self.usage_name = usage_name(self.model, self.key_label)

    def used_today(self) -> int:
        if self.logs is None:
            return 0
        return self.logs.usage(pacific_day(), self.provider).get(self.usage_name, 0)

    def remaining(self) -> int | None:
        return None if self.daily_limit is None else max(0, self.daily_limit - self.used_today())

    def call(self, messages, tools=None, json_mode=False, temperature=0.0, max_tokens=4096):
        if self.daily_limit is not None and self.used_today() >= self.daily_limit:
            raise QuotaExceeded(
                f"{self.provider}/{self.usage_name}: đã dùng hết {self.daily_limit} lượt hôm nay"
            )
        r = self.inner.call(messages, tools, json_mode, temperature, max_tokens)
        if self.logs is not None:
            self.logs.add_usage(
                pacific_day(), self.provider, self.usage_name, r.tokens_in, r.tokens_out
            )
        return r

    def __getattr__(self, name: str) -> Any:  # grounded_search…
        return getattr(self.inner, name)


def _cache_key(
    model: str, messages: list[dict[str, Any]], tools: list[ToolSpec] | None, json_mode: bool
) -> str:
    clean = [{k: v for k, v in m.items() if not k.startswith("_")} for m in messages]
    payload = json.dumps(
        {"m": model, "msgs": clean, "tools": [asdict(t) for t in tools or []], "json": json_mode},
        ensure_ascii=False,
        sort_keys=True,
    )
    return hashlib.sha256(payload.encode()).hexdigest()


class CachedLLM:
    """Cache phản hồi theo nội dung lời gọi (temperature 0) trong logs.db. Dùng cho eval để chạy
    lại không tốn lượt."""

    def __init__(self, inner: Any, logs: LogStore):
        self.inner = inner
        self.logs = logs
        self.provider = inner.provider
        self.model = inner.model

    def call(self, messages, tools=None, json_mode=False, temperature=0.0, max_tokens=4096):
        if temperature != 0.0:
            return self.inner.call(messages, tools, json_mode, temperature, max_tokens)
        key = _cache_key(f"{self.provider}/{self.model}", messages, tools, json_mode)
        hit = self.logs.cache_get(key)
        if hit:
            d = json.loads(hit)
            d["tool_calls"] = [ToolCall(**c) for c in d["tool_calls"]]
            return LLMResponse(**d, cached=True)
        r = self.inner.call(messages, tools, json_mode, temperature, max_tokens)
        d = asdict(r)
        d.pop("cached", None)
        self.logs.cache_put(key, json.dumps(d, ensure_ascii=False))
        return r

    def __getattr__(self, name: str) -> Any:
        return getattr(self.inner, name)


class FallbackLLM:
    """Gọi lần lượt model chính rồi các model dự phòng.

    Hết hạn mức ngày (QuotaExceeded): bỏ model đó tới hết ngày giờ Thái Bình Dương, sang ngày
    mới thì dùng lại model chính. Quá tải hoặc lỗi mạng (Unavailable): chỉ bỏ qua cho lượt gọi
    này. Khóa bị từ chối (KeyInvalid): bỏ tới hết phiên. `provider`/`model` là của lượt gọi
    thành công gần nhất.
    """

    BO_HAN = "*"

    def __init__(self, primary: Any, fallbacks: Any | list[Any] | None = None):
        if fallbacks is not None and not isinstance(fallbacks, list):
            fallbacks = [fallbacks]
        self.primary = primary
        self.chain: list[Any] = [primary, *(fallbacks or [])]
        self.active = primary
        # vị trí trong chain → ngày đã hết lượt, hoặc BO_HAN khi khóa bị từ chối
        self._exhausted: dict[int, str] = {}
        self.switches: list[dict[str, str]] = []  # mỗi lần bỏ qua một model: model, lý do

    @property
    def provider(self) -> str:
        return self.active.provider

    @property
    def model(self) -> str:
        return self.active.model

    def call(self, messages, tools=None, json_mode=False, temperature=0.0, max_tokens=4096):
        today = pacific_day()
        last: LLMError | None = None
        quota: QuotaExceeded | None = None
        for i, llm in enumerate(self.chain):
            if self._exhausted.get(i) in (today, self.BO_HAN):
                continue
            try:
                r = llm.call(messages, tools, json_mode, temperature, max_tokens)
            except QuotaExceeded as e:
                self._exhausted[i] = today
                self._note(llm, "het_luot", e)
                last = quota = e
                continue
            except KeyInvalid as e:
                self._exhausted[i] = self.BO_HAN
                self._note(llm, "khoa_loi", e)
                last = e
                continue
            except Unavailable as e:
                self._note(llm, "qua_tai", e)
                last = e
                continue
            self.active = llm
            return r
        if quota is not None and isinstance(last, KeyInvalid):
            raise quota  # khóa còn lại hết lượt: báo hết lượt, khóa lỗi đã ghi trong switches
        raise last or QuotaExceeded("mọi model đều đã hết lượt hôm nay")

    def _note(self, llm: Any, kind: str, e: Exception) -> None:
        if len(self.chain) > 1:
            name = usage_name(llm.model, getattr(llm, "key_label", ""))
            self.switches.append(
                {
                    "model": f"{llm.provider}/{name}",
                    "loai": kind,
                    "ly_do": str(e)[:300],
                }
            )
            del self.switches[:-50]

    def __getattr__(self, name: str) -> Any:
        return getattr(self.active, name)


# --------------------------------------------------------------------------- embedding


class OllamaEmbedder:
    """Embedding qua Ollama (/api/embed). Dùng để xếp lại kết quả FTS theo nghĩa (engine/vectors.py)
    và dựng vector điều (pipeline/embed_nodes.py). Chạy local nên không đếm lượt."""

    provider = "ollama"

    def __init__(
        self,
        model: str,
        host: str | None = None,
        timeout: float = 120.0,
        keep_alive: str = "30m",
        retry_after: float = 0.0,
    ):
        self.model = model
        self.keep_alive = keep_alive  # giữ model trên GPU giữa các câu (nạp lại mất ~1,5 s)
        # Lỗi thì bỏ qua embedding bấy nhiêu giây (0: không bỏ), để Ollama treo hoặc không chạy
        # không làm mỗi lần tim_kiem phải chờ hết timeout.
        self.retry_after = retry_after
        self._down_until = 0.0
        self.last_ok: bool | None = None  # None: chưa gọi lần nào
        self.so_loi = 0  # số lần gọi không ra vector (lỗi hoặc đang tạm bỏ qua)
        self.client = httpx.Client(
            base_url=host or os.environ.get("OLLAMA_HOST", "http://localhost:11434"),
            timeout=timeout,
        )

    def __call__(self, texts: list[str]) -> list[list[float]]:
        if not texts:
            return []
        if time.monotonic() < self._down_until:
            self.so_loi += 1
            raise Unavailable("tạm bỏ qua embedding sau lỗi gần đây")
        try:
            out = self._embed(texts)
        except LLMError:
            self.last_ok = False
            self.so_loi += 1
            if self.retry_after > 0:
                self._down_until = time.monotonic() + self.retry_after
            raise
        self.last_ok = True
        return out

    @property
    def available(self) -> bool:
        return time.monotonic() >= self._down_until

    def _embed(self, texts: list[str]) -> list[list[float]]:
        try:
            body = {"model": self.model, "input": texts, "keep_alive": self.keep_alive}
            r = self.client.post("/api/embed", json=body)
        except httpx.HTTPError as e:
            raise Unavailable(f"Ollama embedding: {e}") from e
        if r.status_code >= 400:
            raise LLMError(f"Ollama embedding HTTP {r.status_code}: {r.text[:300]}")
        vecs = r.json().get("embeddings") or []
        if len(vecs) != len(texts):
            raise LLMError(f"Ollama trả {len(vecs)} vector cho {len(texts)} văn bản")
        return vecs


def get_embedder(cfg: dict[str, Any], query: bool = False) -> OllamaEmbedder | None:
    """Embedder theo [embed] trong config; None nếu tắt (model rỗng).

    query=True: cho câu tìm lúc chạy, timeout ngắn (timeout_tim) và tạm bỏ qua sau lỗi.
    """
    e = cfg.get("embed", {})
    model = e.get("model", "")
    if not model:
        return None
    if e.get("provider", "ollama") != "ollama":
        raise LLMError(f"chưa hỗ trợ embedding qua {e.get('provider')!r}")
    return OllamaEmbedder(
        model,
        timeout=float(e.get("timeout_tim", 5) if query else e.get("timeout", 120)),
        keep_alive=str(e.get("keep_alive", "30m")),
        retry_after=float(e.get("bo_qua_sau_loi", 60)) if query else 0.0,
    )


# --------------------------------------------------------------------------- tạo từ config


def make_provider(
    provider: str,
    model: str,
    llm_cfg: dict[str, Any] | None = None,
    api_key: str | None = None,
    key_label: str = "",
) -> Any:
    llm_cfg = llm_cfg or {}
    if provider == "gemini":
        return GeminiLLM(model, api_key=api_key, key_label=key_label)
    if provider == "claude":
        return ClaudeLLM(model)
    if provider == "ollama":
        return OllamaLLM(model, num_ctx=int(llm_cfg.get("ollama_num_ctx", 16384)))
    raise LLMError(f"provider không hỗ trợ: {provider!r}")


ROLE_KEYS = {
    # vai trò: (khóa provider, khóa model, provider mặc định)
    "chinh": ("provider", None, "gemini"),
    "chuyen_gia": ("chuyen_gia_provider", "chuyen_gia_model", "gemini"),
    "cham": ("cham_provider", "cham_model", "ollama"),
}


def get_llm(
    cfg: dict[str, Any],
    role: str = "chinh",
    logs: LogStore | None = None,
    cache: bool = False,
) -> Any:
    """LLM cho một vai trò (chinh | chuyen_gia | cham), đã bọc đếm lượt, cache, dự phòng.

    Chuỗi gọi: model của vai trò với từng khóa Gemini (GEMINI_API_KEY, GEMINI_API_KEY_2…), rồi
    (chỉ vai trò chính) từng model trong `fallback`, mỗi model Gemini cũng qua đủ các khóa. Mỗi
    cặp model–khóa đếm lượt riêng.
    """
    load_dotenv()
    llm_cfg = cfg.get("llm", {})
    pkey, mkey, default = ROLE_KEYS[role]
    provider = llm_cfg.get(pkey, default)
    model = llm_cfg.get(mkey) if mkey and llm_cfg.get(mkey) else llm_cfg.get(f"{provider}_model")
    if not model:
        raise LLMError(f"config thiếu model cho {role} ({provider})")

    def wrap(p: str, m: str, api_key: str | None = None, label: str = "") -> Any:
        inner: Any = make_provider(p, m, llm_cfg, api_key=api_key, key_label=label)
        limit = llm_cfg.get(f"{p}_daily_limit")
        inner = TrackedLLM(inner, logs, int(limit) if limit else None)
        if cache and logs is not None:
            inner = CachedLLM(inner, logs)
        return inner

    def wrap_all(p: str, m: str) -> list[Any]:
        if p != "gemini":
            return [wrap(p, m)]
        keys = gemini_keys()
        if not keys:
            raise LLMError("thiếu GEMINI_API_KEY trong .env")
        return [wrap(p, m, key, label) for label, key in keys]

    chain = wrap_all(provider, model)
    if role == "chinh":
        for p, m in fallback_chain(llm_cfg):
            if (p, m) == (provider, model):
                continue
            try:
                chain += wrap_all(p, m)
            except LLMError:  # thiếu khóa hoặc provider lạ: bỏ qua mục này
                continue
    return FallbackLLM(chain[0], chain[1:])


def fallback_chain(llm_cfg: dict[str, Any]) -> list[tuple[str, str]]:
    """Danh sách (provider, model) dự phòng từ `fallback = ["gemini:…", "ollama:…"]`.

    Model có thể chứa dấu hai chấm (qwen2.5:7b-instruct): chỉ tách ở dấu đầu tiên. Còn hỗ trợ
    khóa cũ `fallback_provider` (dùng model mặc định của provider đó).
    """
    items = llm_cfg.get("fallback")
    if items is None and llm_cfg.get("fallback_provider"):
        p = llm_cfg["fallback_provider"]
        return [(p, llm_cfg.get(f"{p}_model", ""))]
    out = []
    for it in items or []:
        p, _, m = str(it).partition(":")
        m = m or llm_cfg.get(f"{p}_model", "")
        if p and m:
            out.append((p.strip(), m.strip()))
    return out
