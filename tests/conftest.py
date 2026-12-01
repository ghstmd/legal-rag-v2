"""Dựng một "repo HF giả" trên đĩa từ tests/fixtures, không cần mạng."""

from __future__ import annotations

import json
from pathlib import Path

import pyarrow as pa
import pyarrow.parquet as pq
import pytest

FIXTURES = Path(__file__).parent / "fixtures"
REVISION = "0123456789abcdef0123456789abcdef01234567"


@pytest.fixture(autouse=True)
def _no_real_secrets(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """Test không đọc .env thật, không thấy khóa API thật trong môi trường, không ghi data/ thật."""
    import os

    for name in list(os.environ):
        if name.startswith(
            ("GEMINI_API_KEY", "TAVILY_API_KEY", "ANTHROPIC_API_KEY", "TURNSTILE_", "USER_DB_URL")
        ):
            monkeypatch.delenv(name)
    monkeypatch.setattr("engine.userstore.ROOT", tmp_path)
    monkeypatch.setattr("agent.llm.load_dotenv", lambda *a, **k: None)
    monkeypatch.setattr("api.main.load_dotenv", lambda *a, **k: None)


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


@pytest.fixture
def fake_hf_vbpl(tmp_path: Path) -> Path:
    """Hai shard văn bản có schema lệch nhau (cột kiểu null) và một nguồn JSONL."""
    root = tmp_path / "remote"
    vb = root / f"tmquan/thuvienphapluat-vn-vbpl@{REVISION}"
    vb.mkdir(parents=True)
    pq.write_table(
        pa.table(
            {
                "id": ["1", "2", "3"],
                "section": ["van-ban", "cong-van", "van-ban"],
                "is_english": [False, False, True],
                "status": ["Còn hiệu lực", None, None],
                "parent_acts": [["91/2015/QH13"], [], []],
                "vn_text": ["Số: 45/2019/QH14 ...", "Kính gửi ...", ""],
                "en_text": [None, None, "Law No ..."],
            }
        ),
        vb / "documents-00000-of-00002.parquet",
    )
    pq.write_table(
        pa.table(
            {
                "id": ["4", "5"],
                "section": ["van-ban", "TCVN"],
                "is_english": [None, False],  # null: không phải bản tiếng Anh
                "status": pa.nulls(2),  # kiểu null như shard thật
                "parent_acts": pa.array([[], []], type=pa.list_(pa.null())),
                "vn_text": ["Số: 01/2020/NĐ-CP ...", "TCVN ..."],
                "en_text": pa.nulls(2),
            }
        ),
        vb / "documents-00001-of-00002.parquet",
    )

    qa = root / f"tmquan/pbgdpl-vn-legal-qna@{REVISION}/data"
    qa.mkdir(parents=True)
    rows = [
        {"item_id": 1, "question_text": "Hỏi?", "answer_text": "Đáp.", "sender_name": "A"},
        {"item_id": 2, "question_text": "Hỏi 2?", "answer_text": "Đáp 2.", "sender_name": None},
    ]
    (qa / "qa.jsonl").write_text(
        "".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows), encoding="utf-8"
    )
    (qa / "listings.jsonl").write_text("{}\n", encoding="utf-8")
    return root


@pytest.fixture
def fake_phapdien_hf(tmp_path: Path) -> Path:
    """data/hf giả cho build_db: <gốc>/<revision>/<bảng>/*.parquet kèm _manifest.json."""
    return write_fake_phapdien(tmp_path / "hf")


def write_fake_phapdien(root: Path) -> Path:
    rev = root / REVISION
    for table in ("tree_nodes", "subjects", "ontology_topics"):
        (rev / table).mkdir(parents=True)
        pq.write_table(
            pa.Table.from_pylist(read_jsonl(f"build/{table}.jsonl")),
            rev / table / f"{table}.parquet",
        )
    docs = read_jsonl("build/documents.jsonl")
    (rev / "documents").mkdir()
    # Hai shard: thứ tự dòng phải giữ đúng qua ranh giới shard (theo tên file).
    pq.write_table(
        pa.Table.from_pylist(docs[6:]), rev / "documents" / "documents-00001-of-00002.parquet"
    )
    pq.write_table(
        pa.Table.from_pylist(docs[:6]), rev / "documents" / "documents-00000-of-00002.parquet"
    )
    (rev / "_manifest.json").write_text(json.dumps({"revision": REVISION}), encoding="utf-8")
    return root


VBPL_REVISION = "fedcba9876543210fedcba9876543210fedcba98"
CITATION_TYPE = pa.list_(
    pa.struct(
        [(k, pa.string()) for k in ("diem", "dieu", "khoan", "kind", "raw", "source", "target")]
    )
)


@pytest.fixture
def fake_vbpl_hf(fake_phapdien_hf: Path) -> Path:
    """Thêm bộ vbpl giả (hai shard) vào cùng gốc data/hf giả với pháp điển."""
    return write_fake_vbpl(fake_phapdien_hf)


def write_fake_vbpl(root: Path) -> Path:
    rev = root / VBPL_REVISION
    (rev / "documents").mkdir(parents=True)
    rows = read_jsonl("build/vbpl_documents.jsonl")
    cols = list(rows[0])
    schema = pa.schema(
        [
            (c, CITATION_TYPE if c == "citations" else pa.list_(pa.string()))
            if c in ("citations", "parent_acts")
            else (c, pa.bool_() if c == "is_english" else pa.string())
            for c in cols
        ]
    )
    half = len(rows) // 2
    for i, part in enumerate((rows[:half], rows[half:])):
        pq.write_table(
            pa.Table.from_pylist(part, schema=schema),
            rev / "documents" / f"documents-0000{i}-of-00002.parquet",
        )
    (rev / "_manifest.json").write_text(json.dumps({"revision": VBPL_REVISION}), encoding="utf-8")
    return root


@pytest.fixture(scope="session")
def fixture_db(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """legal.db dựng một lần từ fixture pháp điển + vbpl + tóm tắt nút, dùng chung cho các test
    engine, agent, api. Chỉ đọc."""
    from datetime import date

    from pipeline.build_db import Expect, build

    base = tmp_path_factory.mktemp("fixture_db")
    root = write_fake_vbpl(write_fake_phapdien(base / "hf"))
    out = base / "legal.db"
    ok, _ = build(
        root,
        REVISION,
        out,
        base / "reports",
        Expect(),
        today=date(2026, 7, 21),
        log=lambda *_: None,
        vbpl_revision=VBPL_REVISION,
        summaries_path=FIXTURES / "build" / "summaries.jsonl",
    )
    assert ok
    return out
