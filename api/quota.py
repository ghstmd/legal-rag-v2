"""Giới hạn ở tầng API: số câu mỗi phiên (khi mở link tạm), HTTP Basic, lượt LLM còn lại.

Lượt gọi LLM được đếm trong logs.db theo model và theo ngày (agent/llm.py, mốc reset nửa đêm
giờ Thái Bình Dương như gói miễn phí của Gemini). Gần chạm hạn mức thì agent tự chuyển sang
model dự phòng; hết hẳn thì báo "hết lượt hôm nay".
"""

from __future__ import annotations

import base64
import os
import secrets
import threading
from typing import Any

from agent.llm import fallback_chain, gemini_keys, pacific_day, usage_name
from engine.store import LogStore


class SessionLimiter:
    def __init__(self, max_per_session: int | None):
        self.max = max_per_session
        self._counts: dict[str, int] = {}
        self._lock = threading.Lock()

    def take(self, session: str | None) -> bool:
        """Ghi nhận một câu; False nếu phiên đã hết lượt."""
        if self.max is None:
            return True
        key = session or "-"
        with self._lock:
            n = self._counts.get(key, 0)
            if n >= self.max:
                return False
            self._counts[key] = n + 1
            return True

    def remaining(self, session: str | None) -> int | None:
        if self.max is None:
            return None
        return max(0, self.max - self._counts.get(session or "-", 0))


def basic_auth_credentials() -> tuple[str, str] | None:
    user, pwd = os.environ.get("API_USER"), os.environ.get("API_PASS")
    return (user, pwd) if user and pwd else None


def check_basic_auth(header: str | None, creds: tuple[str, str]) -> bool:
    if not header or not header.lower().startswith("basic "):
        return False
    try:
        user, _, pwd = base64.b64decode(header[6:]).decode().partition(":")
    except (ValueError, UnicodeDecodeError):
        return False
    return secrets.compare_digest(user, creds[0]) and secrets.compare_digest(pwd, creds[1])


def llm_status(cfg: dict[str, Any], logs: LogStore | None) -> dict[str, Any]:
    """Lượt LLM đã dùng và còn lại hôm nay của model chính, cộng qua mọi khóa Gemini.

    `han_muc` là hạn mức của một khóa; `con_lai` là tổng phần còn lại của các khóa.
    """
    llm = cfg.get("llm", {})
    provider = llm.get("provider", "gemini")
    model = llm.get(f"{provider}_model")
    limit = llm.get(f"{provider}_daily_limit")
    labels = [lb for lb, _ in gemini_keys()] if provider == "gemini" else []
    labels = labels or [""]
    usage = logs.usage(pacific_day(), provider) if logs else {}
    per_key = {lb or "k1": usage.get(usage_name(model, lb), 0) for lb in labels}
    return {
        "provider": provider,
        "model": model,
        "so_khoa": len(labels) if provider == "gemini" else None,
        "da_dung_hom_nay": sum(per_key.values()),
        "theo_khoa": per_key if provider == "gemini" else None,
        "han_muc": limit,
        "con_lai": sum(max(0, int(limit) - n) for n in per_key.values()) if limit else None,
        "du_phong": [f"{p}/{m}" for p, m in fallback_chain(llm)],
    }
