"""Cloudflare Turnstile (tùy chọn): kiểm người thật ở câu đầu của mỗi phiên.

Bật khi .env có TURNSTILE_SITE_KEY và TURNSTILE_SECRET. Miễn phí, không cần tên miền trên
Cloudflare. Khóa thử của Cloudflare: site 1x00000000000000000000AA với secret
1x0000000000000000000000000000000AA luôn đạt, secret 2x0000000000000000000000000000000AA luôn trượt.
"""

from __future__ import annotations

import os
import threading
from collections.abc import Callable

import httpx

VERIFY_URL = "https://challenges.cloudflare.com/turnstile/v0/siteverify"

Verifier = Callable[[str, str | None], bool]


def turnstile_keys() -> tuple[str, str] | None:
    site, secret = os.environ.get("TURNSTILE_SITE_KEY"), os.environ.get("TURNSTILE_SECRET")
    return (site, secret) if site and secret else None


def siteverify(secret: str, timeout: float = 5.0) -> Verifier:
    def verify(token: str, remote_ip: str | None) -> bool:
        data = {"secret": secret, "response": token}
        if remote_ip:
            data["remoteip"] = remote_ip
        try:
            r = httpx.post(VERIFY_URL, data=data, timeout=timeout)
            return bool(r.json().get("success"))
        except (httpx.HTTPError, ValueError):
            return False

    return verify


class SessionGate:
    """Nhớ các phiên đã qua Turnstile (trong RAM); phiên mới phải có token hợp lệ."""

    def __init__(self, verify: Verifier):
        self.verify = verify
        self._ok: set[str] = set()
        self._lock = threading.Lock()

    def passed(self, session: str | None) -> bool:
        return bool(session) and session in self._ok

    def check(self, session: str | None, token: str | None, remote_ip: str | None) -> bool:
        if self.passed(session):
            return True
        if not session or not token or not self.verify(token, remote_ip):
            return False
        with self._lock:
            self._ok.add(session)
        return True
