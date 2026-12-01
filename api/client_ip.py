"""IP người gọi khi app đứng sau Tailscale Funnel, và băm IP để không giữ IP thô.

Funnel là reverse proxy tới http://127.0.0.1:<cổng>. Theo mã nguồn tailscaled
(ipn/ipnlocal/serve.go, tài liệu không ghi), mỗi request được:
- ghi đè `X-Forwarded-For` bằng IP người gọi (Header.Set, nên giá trị client tự gửi bị thay);
- đặt `Tailscale-Funnel-Request: ?1` nếu đi qua Funnel (bản client tự gửi bị xóa trước).

Hai header này chỉ đáng tin khi kết nối tới từ proxy local (`[public] proxy_tin_cay`). Request
tới thẳng từ máy khác thì dùng địa chỉ của kết nối, bỏ qua mọi header.
"""

from __future__ import annotations

import hashlib
import hmac
import ipaddress
import secrets
import threading
from collections.abc import Callable, Iterable

from fastapi import Request

from agent.llm import pacific_day

FUNNEL_HEADER = "tailscale-funnel-request"


def parse_networks(items: Iterable[str]) -> list[ipaddress.IPv4Network | ipaddress.IPv6Network]:
    return [ipaddress.ip_network(s.strip(), strict=False) for s in items if s.strip()]


def _in(host: str | None, nets) -> bool:
    if not host:
        return False
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        return False
    return any(ip in n for n in nets)


def from_trusted_proxy(request: Request, nets) -> bool:
    return _in(request.client.host if request.client else None, nets)


def client_ip(request: Request, nets) -> str:
    """IP người gọi: giá trị cuối của X-Forwarded-For nếu kết nối tới từ proxy tin cậy."""
    peer = request.client.host if request.client else ""
    if from_trusted_proxy(request, nets):
        fwd = request.headers.get("x-forwarded-for", "")
        last = fwd.split(",")[-1].strip()
        if last:
            try:
                return str(ipaddress.ip_address(last))
            except ValueError:
                pass
    return peer or "-"


def qua_funnel(request: Request, nets) -> bool:
    """Request đi qua Funnel (từ Internet), không phải từ máy chủ hay trong tailnet."""
    return from_trusted_proxy(request, nets) and request.headers.get(FUNNEL_HEADER) == "?1"


class IpHasher:
    """HMAC-SHA256 của IP với muối ngẫu nhiên chỉ nằm trong RAM, đổi khi sang ngày mới
    (`pacific_day`). Cùng IP trong một ngày cho cùng giá trị; không đảo ngược được, và không nối
    được giữa các ngày."""

    def __init__(self, day: Callable[[], str] = pacific_day):
        self._day = day
        self._cur: str | None = None
        self._salt = b""
        self._lock = threading.Lock()

    def __call__(self, ip: str) -> str:
        with self._lock:
            d = self._day()
            if d != self._cur:
                self._cur, self._salt = d, secrets.token_bytes(32)
            salt = self._salt
        return hmac.new(salt, ip.encode(), hashlib.sha256).hexdigest()[:32]
