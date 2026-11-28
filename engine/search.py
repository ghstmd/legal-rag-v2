"""Tìm kiếm FTS5 trên legal.db. Hiện mới có phần chuẩn hóa văn bản dùng chung với build_db."""

from __future__ import annotations

import re
import unicodedata

_MARKS_RE = re.compile(r"[̀-ͯ]")


def bo_dau(s: str) -> str:
    """Bỏ dấu tiếng Việt, đ → d, chữ thường. Dùng cho fts_dieu_kd và câu hỏi gõ không dấu."""
    s = _MARKS_RE.sub("", unicodedata.normalize("NFD", s))
    return unicodedata.normalize("NFC", s).replace("đ", "d").replace("Đ", "d").lower()
