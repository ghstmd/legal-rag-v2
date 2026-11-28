from __future__ import annotations

import json
from dataclasses import replace
from pathlib import Path

import pyarrow as pa
import pyarrow.parquet as pq
import pytest
from fsspec.implementations.local import LocalFileSystem

from ingest import download as dl
from tests.conftest import REVISION, read_jsonl

PHAPDIEN_DOC_COLS = (
    "record_id",
    "subject_id",
    "article_id",
    "article_title",
    "chapter_title",
    "source_links",
    "content_text",
    "embedding",  # khai nhầm vẫn phải bị chặn
)


def _phapdien(revision: str = REVISION) -> dl.Dataset:
    return dl.Dataset(
        key="phapdien",
        repo_id="tmquan/phapdien-moj-gov-vn",
        revision=revision,
        role="corpus",
        tables=(
            dl.Table("documents", "documents-*.parquet", PHAPDIEN_DOC_COLS),
            dl.Table("subjects", "subjects.parquet", ()),
        ),
    )


def _run(ds: dl.Dataset, fake_hf: Path, out: Path, **kw) -> Path:
    template = str(fake_hf) + "/{repo_id}@{revision}"
    return dl.download_dataset(
        ds, LocalFileSystem(), out, remote_template=template, log=lambda *_: None, **kw
    )


def test_tai_dung_cot_va_bo_embedding(fake_hf: Path, tmp_path: Path) -> None:
    dest = _run(_phapdien(), fake_hf, tmp_path / "hf")

    assert dest == tmp_path / "hf" / REVISION
    files = sorted((dest / "documents").glob("*.parquet"))
    assert [f.name for f in files] == [
        "documents-00000-of-00002.parquet",
        "documents-00001-of-00002.parquet",
    ]
    table = pq.read_table(files)
    assert table.column_names == [c for c in PHAPDIEN_DOC_COLS if c != "embedding"]
    assert table.num_rows == len(read_jsonl("phapdien_documents.jsonl"))
    assert not (dest / "embeddings").exists()


def test_bang_khong_khai_cot_lay_het_tru_embedding(fake_hf: Path, tmp_path: Path) -> None:
    ds = dl.Dataset(
        "hdpl",
        "tmquan/thuvienphapluat-vn-hdpl",
        REVISION,
        "eval",
        (dl.Table("documents", "documents-*.parquet"),),
    )
    dest = _run(ds, fake_hf, tmp_path / "hf")
    cols = pq.read_schema(next((dest / "documents").glob("*.parquet"))).names
    assert "embedding" not in cols
    assert {"question", "answer", "citations", "scraped_at"} <= set(cols)


def test_manifest(fake_hf: Path, tmp_path: Path) -> None:
    dest = _run(_phapdien(), fake_hf, tmp_path / "hf")
    m = json.loads((dest / dl.MANIFEST).read_text(encoding="utf-8"))
    assert m["repo_id"] == "tmquan/phapdien-moj-gov-vn"
    assert m["revision"] == REVISION
    assert m["tables"]["documents"]["rows"] == len(read_jsonl("phapdien_documents.jsonl"))
    assert m["tables"]["subjects"]["files"] == ["subjects.parquet"]
    assert "embedding" not in m["tables"]["documents"]["columns"]


def test_chay_lai_khong_tai_lai(fake_hf: Path, tmp_path: Path) -> None:
    out = tmp_path / "hf"
    dest = _run(_phapdien(), fake_hf, out)
    f = dest / "subjects" / "subjects.parquet"
    pq.write_table(pa.table({"marker": [1]}), f)  # nếu tải lại sẽ bị ghi đè

    _run(_phapdien(), fake_hf, out)
    assert pq.read_schema(f).names == ["marker"]

    _run(_phapdien(), fake_hf, out, force=True)
    assert "subject_id" in pq.read_schema(f).names


@pytest.mark.parametrize("rev", ["", "main", "abc123", REVISION.upper()])
def test_bat_buoc_sha_day_du(rev: str, fake_hf: Path, tmp_path: Path) -> None:
    with pytest.raises(dl.DownloadError, match="SHA"):
        _run(_phapdien(rev), fake_hf, tmp_path / "hf")


def test_cot_khong_ton_tai_bao_loi(fake_hf: Path, tmp_path: Path) -> None:
    ds = replace(_phapdien(), tables=(dl.Table("documents", "documents-*.parquet", ("khong_co",)),))
    with pytest.raises(dl.DownloadError, match="khong_co"):
        _run(ds, fake_hf, tmp_path / "hf")


def test_glob_khong_khop_bao_loi(fake_hf: Path, tmp_path: Path) -> None:
    ds = replace(_phapdien(), tables=(dl.Table("x", "khong-co-*.parquet"),))
    with pytest.raises(dl.DownloadError, match="không có file"):
        _run(ds, fake_hf, tmp_path / "hf")


def test_inspect_in_schema_va_3_dong(fake_hf: Path, tmp_path: Path) -> None:
    out = tmp_path / "hf"
    _run(_phapdien(), fake_hf, out)
    text = dl.inspect_dataset(_phapdien(), out, n=3, limit=50)
    assert "## documents: 22 dòng, 2 file" in text
    assert "content_text: string" in text
    assert text.count("--- dòng mẫu") == 3 + 2  # documents: 3, subjects chỉ có 2 dòng
    assert "ký tự)" in text  # chuỗi dài bị cắt


def test_config_that_hop_le() -> None:
    datasets = {d.key: d for d in dl.load_datasets()}
    assert set(datasets) == {"phapdien", "vbpl", "hdpl", "pbgdpl"}
    for d in datasets.values():
        for t in d.tables:
            assert not any(dl.DROP_COLUMN_RE.search(c) for c in t.columns), (d.key, t.name)
    assert all(dl.SHA_RE.match(d.revision) for d in datasets.values())
    assert {k for k, d in datasets.items() if d.role == "eval"} == {"hdpl", "pbgdpl"}
    assert "sender_name" not in datasets["pbgdpl"].tables[0].columns


VBPL = dl.Dataset(
    "vbpl",
    "tmquan/thuvienphapluat-vn-vbpl",
    REVISION,
    "corpus",
    (
        dl.Table(
            "documents",
            "documents-*.parquet",
            ("id", "status", "parent_acts", "vn_text"),
            (dl.Where("is_english", "!=", True), dl.Where("section", "==", "van-ban")),
        ),
    ),
)


def test_loc_dong_va_hop_nhat_schema(fake_hf_vbpl: Path, tmp_path: Path) -> None:
    dest = _run(VBPL, fake_hf_vbpl, tmp_path / "hf")
    files = sorted((dest / "documents").glob("*.parquet"))
    schemas = [pq.read_schema(f) for f in files]
    assert schemas[0].equals(schemas[1])  # shard 2 đã ép null -> string, list<string>
    assert schemas[0].field("status").type == pa.string()
    assert schemas[0].field("parent_acts").type == pa.list_(pa.string())

    table = pq.read_table(files)
    # Bỏ cong-van (2), bản tiếng Anh (3), TCVN (5); is_english null (4) được giữ.
    assert table["id"].to_pylist() == ["1", "4"]
    assert table.column_names == ["id", "status", "parent_acts", "vn_text"]  # cột lọc không giữ

    m = json.loads((dest / dl.MANIFEST).read_text(encoding="utf-8"))
    assert m["tables"]["documents"]["rows"] == 2
    assert m["tables"]["documents"]["where"][0] == {
        "column": "is_english",
        "op": "!=",
        "value": True,
    }


def test_in_va_not_in() -> None:
    t = pa.table({"x": ["a", "b", None, "c"]})
    keep_in = t.filter(dl.where_mask(t, [dl.Where("x", "in", ["a", "c"])]))
    keep_not = t.filter(dl.where_mask(t, [dl.Where("x", "not_in", ["a", "c"])]))
    assert keep_in["x"].to_pylist() == ["a", "c"]
    assert keep_not["x"].to_pylist() == ["b", None]
    with pytest.raises(dl.DownloadError, match="op"):
        dl.where_mask(t, [dl.Where("x", "like", "a")])


def test_jsonl_trong_thu_muc_con(fake_hf_vbpl: Path, tmp_path: Path) -> None:
    ds = dl.Dataset(
        "pbgdpl",
        "tmquan/pbgdpl-vn-legal-qna",
        REVISION,
        "eval",
        (dl.Table("qa", "data/qa.jsonl", ("item_id", "question_text", "answer_text")),),
    )
    dest = _run(ds, fake_hf_vbpl, tmp_path / "hf")
    assert [f.name for f in (dest / "qa").iterdir()] == ["qa.parquet"]
    table = pq.read_table(dest / "qa" / "qa.parquet")
    assert table.column_names == ["item_id", "question_text", "answer_text"]  # không có sender_name
    assert table.num_rows == 2
