"""Giới hạn ở tầng API: số câu mỗi phiên, mỗi IP, ngân sách lượt Gemini cả ngày; HTTP Basic.

Lượt gọi LLM được đếm trong logs.db theo model và theo ngày (agent/llm.py, mốc reset nửa đêm
giờ Thái Bình Dương, tức 15:00 giờ Việt Nam, như gói miễn phí của Gemini). Bộ đếm theo phiên và
theo IP chỉ giữ trong RAM: app chạy một tiến trình, khởi động lại thì đếm lại từ đầu.
"""

from __future__ import annotations

import base64
import os
import secrets
import threading
import time
from collections import deque
from collections.abc import Callable
from typing import Any

from agent.llm import fallback_chain, pacific_day
from engine.store import LogStore

HET_LUOT_NGAY = "Đã hết lượt hôm nay, hạn mức làm mới lúc 15:00 giờ Việt Nam."


class SessionLimiter:
    def __init__(self, max_per_session: int | None):
        self.max = max_per_session
        self._counts: dict[str, int] = {}
        self._lock = threading.Lock()

    def can_take(self, session: str | None) -> bool:
        return self.max is None or self._counts.get(session or "-", 0) < self.max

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

    def used(self, session: str | None) -> int:
        return self._counts.get(session or "-", 0)


class IpLimiter:
    """Số câu theo IP (đã băm): cửa sổ trượt 60 giây và đếm theo ngày `pacific_day`."""

    def __init__(
        self,
        per_minute: int | None,
        per_day: int | None,
        clock: Callable[[], float] = time.monotonic,
        day: Callable[[], str] = pacific_day,
    ):
        self.per_minute = per_minute
        self.per_day = per_day
        self._clock = clock
        self._day = day
        self._recent: dict[str, deque[float]] = {}
        self._daily: dict[str, int] = {}
        self._cur_day: str | None = None
        self._lock = threading.Lock()

    def _roll(self) -> float:
        d = self._day()
        if d != self._cur_day:
            self._cur_day, self._daily = d, {}
        now = self._clock()
        for k in list(self._recent):
            q = self._recent[k]
            while q and now - q[0] >= 60:
                q.popleft()
            if not q:
                del self._recent[k]
        return now

    def check(self, key: str) -> tuple[str, int | None] | None:
        """None nếu còn lượt; nếu không thì (mã lỗi, số giây nên chờ hoặc None)."""
        with self._lock:
            now = self._roll()
            if self.per_day is not None and self._daily.get(key, 0) >= self.per_day:
                return ("het_luot_ngay_ip", None)
            q = self._recent.get(key)
            if self.per_minute is not None and q and len(q) >= self.per_minute:
                return ("qua_nhanh", max(1, int(60 - (now - q[0])) + 1))
            return None

    def usage(self, key: str) -> tuple[int, int]:
        """(số câu trong 60 giây gần nhất, số câu hôm nay) của một IP đã băm. Chỉ đọc."""
        with self._lock:
            self._roll()
            return len(self._recent.get(key, ())), self._daily.get(key, 0)

    def record(self, key: str) -> None:
        with self._lock:
            now = self._roll()
            self._recent.setdefault(key, deque()).append(now)
            self._daily[key] = self._daily.get(key, 0) + 1


def basic_auth_credentials(
    user_var: str = "API_USER", pass_var: str = "API_PASS"
) -> tuple[str, str] | None:
    """Tên và mật khẩu HTTP Basic từ biến môi trường; thiếu một trong hai thì không bật."""
    user, pwd = os.environ.get(user_var), os.environ.get(pass_var)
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
    """Lượt LLM đã dùng và còn lại hôm nay của model chính."""
    llm = cfg.get("llm", {})
    provider = llm.get("provider", "gemini")
    model = llm.get(f"{provider}_model")
    limit = llm.get(f"{provider}_daily_limit")
    used = (logs.usage(pacific_day(), provider) if logs else {}).get(model, 0)
    return {
        "provider": provider,
        "model": model,
        "da_dung_hom_nay": used,
        "han_muc": limit,
        "con_lai": max(0, int(limit) - used) if limit else None,
        "du_phong": [f"{p}/{m}" for p, m in fallback_chain(llm)],
    }


def gemini_remaining(cfg: dict[str, Any], logs: LogStore | None) -> int | None:
    """Tổng lượt còn lại hôm nay của các model Gemini trong chuỗi (chính và dự phòng).

    None nếu chuỗi không có model Gemini nào có hạn mức (khi đó không chặn theo ngân sách).
    """
    llm = cfg.get("llm", {})
    limit = llm.get("gemini_daily_limit")
    if not limit:
        return None
    provider = llm.get("provider", "gemini")
    chain = [(provider, llm.get(f"{provider}_model")), *fallback_chain(llm)]
    models = list(dict.fromkeys(m for p, m in chain if p == "gemini" and m))
    if not models:
        return None
    usage = logs.usage(pacific_day(), "gemini") if logs else {}
    return sum(max(0, int(limit) - usage.get(m, 0)) for m in models)
