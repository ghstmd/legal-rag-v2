"""Dựng một "repo HF giả" trên đĩa từ tests/fixtures, không cần mạng."""

from __future__ import annotations

import json
from pathlib import Path

import pyarrow as pa
import pyarrow.parquet as pq
import pytest

FIXTURES = Path(__file__).parent / "fixtures"
REVISION = "0123456789abcdef0123456789abcdef01234567"


def read_jsonl(name: str) -> list[dict]:
    with (FIXTURES / name).open(encoding="utf-8") as f:
        return [json.loads(line) for line in f if line.strip()]


def _with_noise(rows: list[dict]) -> pa.Table:
    """Thêm cột embedding và một cột thừa như bộ thật, để kiểm tra bị bỏ."""
    t = pa.Table.from_pylist(rows)
    t = t.append_column("embedding", pa.array([[0.1, 0.2, 0.3]] * len(rows)))
    return t.append_column("scraped_at", pa.array(["2026-07-21"] * len(rows)))


@pytest.fixture
def fake_hf(tmp_path: Path) -> Path:
    """Gốc chứa <repo_id>@<revision>/ với parquet nhỏ, bố cục giống repo HF."""
    root = tmp_path / "remote"

    pd = root / f"tmquan/phapdien-moj-gov-vn@{REVISION}"
    pd.mkdir(parents=True)
    docs = read_jsonl("phapdien_documents.jsonl")
    half = len(docs) // 2
    pq.write_table(_with_noise(docs[:half]), pd / "documents-00000-of-00002.parquet")
    pq.write_table(_with_noise(docs[half:]), pd / "documents-00001-of-00002.parquet")
    pq.write_table(
        pa.Table.from_pylist(read_jsonl("phapdien_subjects.jsonl")), pd / "subjects.parquet"
    )
    # Không được tải: không khớp glob của bảng nào.
    pq.write_table(
        pa.table({"record_id": ["x"], "embedding": [[1.0]]}),
        pd / "embeddings-00000-of-00001.parquet",
    )
    (pd / "README.md").write_text("# fake\n", encoding="utf-8")

    hd = root / f"tmquan/thuvienphapluat-vn-hdpl@{REVISION}"
    hd.mkdir(parents=True)
    pq.write_table(
        _with_noise(read_jsonl("hdpl_documents.jsonl")), hd / "documents-00000-of-00001.parquet"
    )
    return root
