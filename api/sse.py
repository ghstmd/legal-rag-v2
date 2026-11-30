"""Server-Sent Events cho /api/chat: chạy agent ở luồng riêng, đẩy từng sự kiện ra ngay.

Sự kiện: buoc (bắt đầu một tool), buoc_xong, ui (mở văn bản gốc ở khung bên), token (từng
đoạn câu trả lời), trich_dan, ket_thuc (kèm số lượt gọi LLM, thời gian), loi.
"""

from __future__ import annotations

import json
import queue
import threading
from collections.abc import Callable, Iterator
from typing import Any

_DONE = object()


def format_event(name: str, data: Any) -> str:
    payload = json.dumps(data, ensure_ascii=False)
    return f"event: {name}\ndata: {payload}\n\n"


def chunk_text(text: str, size: int = 40) -> Iterator[str]:
    """Cắt câu trả lời thành các đoạn theo từ, để giao diện hiện dần."""
    words = text.split(" ")
    buf: list[str] = []
    for i, word in enumerate(words):
        buf.append(word)
        if sum(len(w) + 1 for w in buf) >= size or i == len(words) - 1:
            yield " ".join(buf) + (" " if i < len(words) - 1 else "")
            buf = []


def stream(
    run: Callable[[Callable[[str, dict[str, Any]], None]], dict[str, Any]],
    finish: Callable[[dict[str, Any]], dict[str, Any]],
    heartbeat: float = 15.0,
) -> Iterator[str]:
    """run(emit) chạy agent và trả kết quả; finish(kết quả) trả payload của ket_thuc."""
    q: queue.Queue[Any] = queue.Queue()

    def emit(name: str, data: dict[str, Any]) -> None:
        if name != "trich_dan":  # trích dẫn gửi sau phần token, theo kết quả cuối
            q.put((name, data))

    def worker() -> None:
        try:
            q.put(("_result", run(emit)))
        except Exception as e:  # lỗi bất ngờ: báo cho giao diện thay vì treo kết nối
            q.put(("loi", {"thong_bao": f"{type(e).__name__}: {e}"}))
        finally:
            q.put(_DONE)

    threading.Thread(target=worker, daemon=True).start()
    while True:
        try:
            item = q.get(timeout=heartbeat)
        except queue.Empty:
            yield ": ping\n\n"
            continue
        if item is _DONE:
            return
        name, data = item
        if name == "_result":
            for part in chunk_text(data.get("markdown") or ""):
                yield format_event("token", {"text": part})
            for c in data.get("trich_dan") or []:
                yield format_event("trich_dan", c)
            yield format_event("ket_thuc", finish(data))
        else:
            yield format_event(name, data)
