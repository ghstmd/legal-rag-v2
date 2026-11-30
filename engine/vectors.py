"""Vector điều pháp điển để xếp lại kết quả FTS theo nghĩa (quyết định ở cổng G2).

Không phải vector DB: không có chỉ mục, không tìm trên cả kho. Bảng `vec_dieu` trong legal.db
giữ một vector int8 (kèm hệ số) cho mỗi điều; lúc chạy chỉ đọc vector của khoảng 100 ứng viên
FTS và tính tích vô hướng bằng Python thuần.

Bộ đệm (`data/embeddings.db`, không commit) lưu vector theo (model, mã băm văn bản), nên dựng lại
legal.db thì chỉ phải embedding các điều đổi nội dung.
"""

from __future__ import annotations

import hashlib
import math
import sqlite3
import struct
from collections.abc import Callable, Iterable, Sequence
from pathlib import Path
from typing import Any

MAX_CHARS = 1000  # văn bản mỗi điều đưa vào model embedding: tên + nội dung, cắt ở đây

Embed = Callable[[list[str]], list[list[float]]]


def node_text(title: str | None, content: str | None, max_chars: int = MAX_CHARS) -> str:
    return ((title or "") + "\n" + " ".join((content or "").split()))[:max_chars]


def text_hash(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:32]


def pack(v: Sequence[float]) -> bytes:
    """Chuẩn hóa rồi đóng gói float16 (2 byte mỗi chiều)."""
    n = math.sqrt(sum(x * x for x in v)) or 1.0
    return struct.pack(f"<{len(v)}e", *(x / n for x in v))


def unpack(b: bytes) -> tuple[float, ...]:
    return struct.unpack(f"<{len(b) // 2}e", b)


def pack_i8(v: Sequence[float]) -> bytes:
    """Lượng tử int8 kèm hệ số float32 (4 + d byte): vector 1024 chiều vừa 3 dòng một trang 4 KB
    của SQLite, còn float16 (2048 byte) chỉ vừa 1 dòng một trang."""
    v = normalize(v)
    m = max((abs(x) for x in v), default=0.0) or 1.0
    q = [max(-127, min(127, round(x / m * 127))) for x in v]
    return struct.pack("<f", m / 127) + struct.pack(f"<{len(q)}b", *q)


def unpack_i8(b: bytes) -> tuple[float, ...]:
    (s,) = struct.unpack_from("<f", b)
    return tuple(x * s for x in struct.unpack_from(f"<{len(b) - 4}b", b, 4))


def normalize(v: Sequence[float]) -> list[float]:
    n = math.sqrt(sum(x * x for x in v)) or 1.0
    return [x / n for x in v]


# --------------------------------------------------------------------------- bộ đệm


CACHE_SCHEMA = """
CREATE TABLE IF NOT EXISTS emb (
  model TEXT NOT NULL,
  sha   TEXT NOT NULL,
  v     BLOB NOT NULL,
  PRIMARY KEY (model, sha)
) WITHOUT ROWID;
"""


def fill_cache(
    cache: Path,
    model: str,
    texts: dict[str, str],
    embed: Embed,
    batch: int = 64,
    log=print,
) -> dict[str, int]:
    """Embedding các văn bản chưa có trong bộ đệm (theo mã băm). Ghi theo lô: dừng giữa chừng
    thì lần sau làm tiếp. `texts`: node_id → văn bản."""
    cache.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(cache)
    con.executescript(CACHE_SCHEMA)
    have = {r[0] for r in con.execute("SELECT sha FROM emb WHERE model = ?", (model,))}
    todo: dict[str, str] = {}
    for t in texts.values():
        h = text_hash(t)
        if h not in have:
            todo.setdefault(h, t)
    items = list(todo.items())
    for i in range(0, len(items), batch):
        chunk = items[i : i + batch]
        vecs = embed([t for _, t in chunk])
        if len(vecs) != len(chunk):
            raise ValueError(f"model trả {len(vecs)} vector cho {len(chunk)} văn bản")
        con.executemany(
            "INSERT OR REPLACE INTO emb VALUES (?, ?, ?)",
            [(model, h, pack(v)) for (h, _), v in zip(chunk, vecs, strict=True)],
        )
        con.commit()
        if (i // batch) % 50 == 0:
            log(f"  embedding {i + len(chunk)}/{len(items)}")
    con.close()
    return {"tong": len(texts), "da_co": len(texts) - len(items), "moi": len(items)}


# --------------------------------------------------------------------------- legal.db


VEC_SCHEMA = """
DROP TABLE IF EXISTS vec_dieu;
CREATE TABLE vec_dieu (
  node_id TEXT PRIMARY KEY,
  v       BLOB NOT NULL
);
"""


def dieu_texts(con: sqlite3.Connection, max_chars: int = MAX_CHARS) -> dict[str, str]:
    rows = con.execute("SELECT id, title, content FROM nodes WHERE kind = 'dieu' ORDER BY rowid")
    return {r[0]: node_text(r[1], r[2], max_chars) for r in rows}


def write_vectors(db: Path, cache: Path, model: str, max_chars: int = MAX_CHARS) -> dict[str, Any]:
    """Chép vector từ bộ đệm vào bảng vec_dieu của db (đang dựng hoặc đã dựng, chưa mở chỉ đọc).

    Điều chưa có trong bộ đệm thì không có vector (xếp lại coi như điểm 0). Ghi meta embed_model.
    """
    con = sqlite3.connect(db)
    texts = dieu_texts(con, max_chars)
    con.executescript(VEC_SCHEMA)
    con.execute("ATTACH DATABASE ? AS c", (str(cache),))
    found = 0
    rows: list[tuple[str, bytes]] = []
    get = con.execute
    for nid, t in texts.items():
        r = get("SELECT v FROM c.emb WHERE model = ? AND sha = ?", (model, text_hash(t))).fetchone()
        if r:
            rows.append((nid, pack_i8(unpack(r[0]))))
            found += 1
    con.executemany("INSERT INTO vec_dieu VALUES (?, ?)", rows)
    con.commit()
    con.execute("DETACH DATABASE c")
    meta = {"embed_model": model, "embed_max_chars": str(max_chars)} if found else {}
    for k, v in meta.items():
        con.execute("INSERT OR REPLACE INTO meta (key, value) VALUES (?, ?)", (k, v))
    con.commit()
    con.close()
    return {"model": model, "so_dieu": len(texts), "co_vector": found}


def load(con: sqlite3.Connection, ids: Iterable[str]) -> dict[str, tuple[float, ...]]:
    ids = list(dict.fromkeys(ids))
    if not ids:
        return {}
    try:
        rows = con.execute(
            f"SELECT node_id, v FROM vec_dieu WHERE node_id IN ({','.join('?' * len(ids))})", ids
        ).fetchall()
    except sqlite3.OperationalError:  # legal.db dựng trước khi có vec_dieu
        return {}
    return {r[0]: unpack_i8(r[1]) for r in rows}


def rerank(
    query_vec: Sequence[float], ids: list[str], vecs: dict[str, Sequence[float]]
) -> list[str]:
    """Xếp ids theo độ tương đồng cosine với câu tìm; id không có vector xuống cuối, giữ thứ tự."""
    q = normalize(query_vec)

    def sim(i: str) -> float:
        v = vecs.get(i)
        return sum(a * b for a, b in zip(q, v, strict=False)) if v is not None else -2.0

    pos = {x: k for k, x in enumerate(ids)}
    return sorted(ids, key=lambda x: (-sim(x), pos[x]))
