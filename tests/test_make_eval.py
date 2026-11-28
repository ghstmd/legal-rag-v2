"""make_eval trên tests/fixtures/build: legal.db dựng từ fixture pháp điển + vbpl, hdpl giả."""

from __future__ import annotations

import json
from datetime import date
from pathlib import Path

import pyarrow as pa
import pyarrow.parquet as pq
import pytest

from pipeline import make_eval as me
from pipeline.build_db import Expect, build
from tests.conftest import REVISION, VBPL_REVISION, read_jsonl

HDPL_REVISION = "0000000000000000000000000000000000000hd1"
FLAGS = pa.struct(
    [
        ("has_ad", pa.bool_()),
        ("has_jagged", pa.bool_()),
        ("kinds", pa.list_(pa.string())),
        ("n_flags", pa.int64()),
        ("n_high", pa.int64()),
    ]
)


@pytest.fixture
def setup(fake_vbpl_hf: Path, tmp_path: Path):
    db = tmp_path / "legal.db"
    ok, _ = build(
        fake_vbpl_hf,
        REVISION,
        db,
        tmp_path / "reports",
        Expect(),
        today=date(2026, 7, 21),
        log=lambda *_: None,
        vbpl_revision=VBPL_REVISION,
    )
    assert ok
    hd = fake_vbpl_hf / HDPL_REVISION / "documents"
    hd.mkdir(parents=True)
    rows = read_jsonl("build/hdpl_eval.jsonl")
    schema = pa.schema(
        [(c, pa.string()) for c in ("id", "url", "question", "answer")]
        + [("content_flag_summary", FLAGS)]
    )
    pq.write_table(
        pa.Table.from_pylist(rows, schema=schema), hd / "documents-00000-of-00001.parquet"
    )
    return db, hd, tmp_path


def _run(setup, n: int = 3, seed: int = 1):
    db, hd, tmp = setup
    out = tmp / "eval" / "hdpl_v0.jsonl"
    meta = me.make_eval(
        hd, db, out, tmp / "cache", n, 0.34, seed, HDPL_REVISION, log=lambda *_: None
    )
    records = [json.loads(line) for line in out.read_text(encoding="utf-8").splitlines()]
    return records, meta, out, tmp / "cache" / "hdpl_v0_duyet.md"


def test_filters_and_pool(setup):
    _, meta, _, _ = _run(setup)
    loc = meta["loc"]
    assert loc["tong"] == 12
    assert loc["du_dieu_kien"] == 4  # h1, h2, h3, h11
    assert loc["loai_trich_dan_khong_noi_duoc"] == 2  # h4: Điều 99 không có; h12: không có NGUON
    assert loc["loai_khong_co_trich_dan_dieu"] == 1  # h5
    assert loc["loai_dang_cau_hoi"] == 1  # h6 "TOÀN VĂN Công văn"
    assert loc["loai_co_noi_dung"] == 1  # h7 n_high
    assert loc["loai_trung_cau_hoi"] == 1  # h8 trùng h1 sau khi bỏ tên người hỏi
    assert loc["loai_tieu_de_cau_khach"] == 1  # h9 "mới nhất năm 2025"
    assert loc["loai_qua_nhieu_dieu"] == 1  # h10: 5 điều
    assert loc["trich_dan_sua_doi_bo_qua"] == 1  # h2: "được sửa đổi bởi khoản 2 Điều 1 …"
    assert meta["tap_ung_vien"]["theo_nhom"] == {"don_gian": 3, "nhieu_de_muc": 1}


def test_records(setup):
    records, meta, _, _ = _run(setup)
    assert [r["id"] for r in records] == ["q0001", "q0002", "q0003"]
    assert [r["nhom"] for r in records].count("nhieu_de_muc") == 1
    by_src = {r["nguon"]["id"]: r for r in records}
    assert set(by_src) <= {"h1", "h2", "h3", "h11"}
    for r in records:
        assert set(r) == {
            "id",
            "nhom",
            "cau_hoi",
            "trich_dan_vang",
            "dieu_ids",
            "y_chinh",
            "hanh_vi",
            "chu_de",
            "nguon",
            "duyet",
        }
        assert r["hanh_vi"] == "tra_loi" and r["duyet"] is None and r["y_chinh"] == []
        assert r["chu_de"] == ["Dân sự"]
    assert by_src["h3"]["dieu_ids"] == ["dieu:r01", "dieu:r08"]  # hai đề mục: s1 và s2
    assert by_src["h3"]["trich_dan_vang"] == [
        "Điều 1 Luật 10/2020/QH14",
        "Điều 8 Luật 10/2020/QH14",
    ]
    assert meta["bo_eval"]["theo_nhom"] == {"don_gian": 2, "nhieu_de_muc": 1}
    assert meta["hf_revision_hdpl"] == HDPL_REVISION
    assert meta["legal_db"]["hf_revision_vbpl"] == VBPL_REVISION


def test_name_amendment_and_question_cleaning(setup):
    records, _, _, _ = _run(setup, n=10)
    by_src = {r["nguon"]["id"]: r for r in records}
    assert len(records) == 4  # n lớn hơn tập ứng viên: lấy hết
    # Tên + năm: "Luật Thử nghiệm pháp luật 2020" → Luật 10/2020/QH14.
    assert by_src["h1"]["dieu_ids"] == ["dieu:r02"]
    assert by_src["h1"]["trich_dan_vang"] == ["Điều 2 Luật Thử nghiệm pháp luật 2020"]
    assert by_src["h1"]["cau_hoi"] == "Cho tôi hỏi hợp đồng thử nghiệm phải lập thế nào?"
    # Văn bản sửa đổi đứng sau "được sửa đổi bởi" không thành trích dẫn vàng.
    assert by_src["h2"]["dieu_ids"] == ["dieu:r03"]
    assert by_src["h2"]["cau_hoi"] == "Hồ sơ thử nghiệm gồm những gì?"
    assert by_src["h11"]["dieu_ids"] == ["dieu:r04"]


def test_answers_stay_out_of_dataset(setup):
    _, _, out, review = _run(setup)
    data = out.read_text(encoding="utf-8")
    assert "Căn cứ" not in data and "quy định:" not in data
    text = review.read_text(encoding="utf-8")
    assert "Trích câu trả lời hdpl" in text and "Căn cứ" in text


def test_seed_is_deterministic(setup):
    a, _, _, _ = _run(setup, seed=5)
    b, _, _, _ = _run(setup, seed=5)
    assert a == b


def test_clean_question():
    assert me.clean_question("Xin hỏi: Khi nào được miễn?- Câu hỏi của anh Hưng (Quảng Bình).") == (
        "Xin hỏi: Khi nào được miễn?"
    )
    assert (
        me.clean_question("Có phải đăng ký không?\nMong được tư vấn.") == "Có phải đăng ký không?"
    )
    assert me.clean_question("Anh trai tôi có được hưởng thừa kế không?") == (
        "Anh trai tôi có được hưởng thừa kế không?"
    )


def test_main_requires_db(tmp_path: Path, capsys):
    cfg = tmp_path / "config.toml"
    cfg.write_text(
        f"""
[paths]
legal_db = "{tmp_path / "khong_co.db"}"

[datasets.hdpl]
repo_id = "tmquan/thuvienphapluat-vn-hdpl"
revision = "{HDPL_REVISION}"
""",
        encoding="utf-8",
    )
    assert me.main(["--config", str(cfg)]) == 2
    assert "make build" in capsys.readouterr().err


def test_quotas_and_exclude(setup):
    db, hd, tmp = setup
    out = tmp / "eval" / "v1.jsonl"
    meta = me.make_eval(
        hd,
        db,
        out,
        tmp / "cache",
        0,
        0.0,
        3,
        HDPL_REVISION,
        log=lambda *_: None,
        quotas={"doi_thuong": 1, "don_gian": 5, "nhieu_de_muc": 1},
        exclude={"h1"},
        id_start=101,
    )
    rows = [json.loads(x) for x in out.read_text(encoding="utf-8").splitlines()]
    assert meta["loc"]["loai_da_co_trong_bo_khac"] == 1
    assert "h1" not in {r["nguon"]["id"] for r in rows}
    assert rows[0]["id"] == "q0101"
    groups = {r["nguon"]["id"]: r["nhom"] for r in rows}
    assert groups["h3"] == "nhieu_de_muc"
    assert set(groups) == {"h2", "h3", "h11"}
    assert all(g in ("don_gian", "doi_thuong", "nhieu_de_muc") for g in groups.values())


def test_loi_thoi_questions(setup):
    db, _, tmp = setup
    out = tmp / "loi_thoi.jsonl"
    me.make_loi_thoi(db, out, n=10, seed=1, id_start=211, log=lambda *_: None)
    rows = [json.loads(x) for x in out.read_text(encoding="utf-8").splitlines()]
    ids = {r["dieu_ids"][0] for r in rows}
    assert ids <= {"dieu:r01", "dieu:r02", "dieu:r03", "dieu:r04", "dieu:r08"}
    assert "dieu:r07" not in ids  # không lỗi thời
    r = next(x for x in rows if x["dieu_ids"] == ["dieu:r02"])
    assert r["cau_hoi"] == "Pháp luật quy định thế nào về giải thích từ ngữ?"
    assert r["can_canh_bao_loi_thoi"] and r["van_ban_moi"] == ["30/2024/QH15"]
    assert rows[0]["id"] == "q0211" and r["hanh_vi"] == "tra_loi"


def test_fill_key_points(setup):
    _db, hd, _tmp = setup
    _, _, out, _ = _run(setup, n=10)

    def gen(system: str, user: str) -> str:
        assert "<tra_loi>" in user
        if "Thí điểm" in user:
            return "không phải json"
        return json.dumps({"y_chinh": ["Ý một.", "Ý hai."]})

    st = me.fill_key_points(out, hd, gen, log=lambda *_: None)
    assert st == {"can": 4, "dien": 3, "loi": 1}
    rows = [json.loads(x) for x in out.read_text(encoding="utf-8").splitlines()]
    filled = [r for r in rows if r["y_chinh"]]
    assert len(filled) == 3 and all(r["y_chinh_nguon"] == "rut_tu_hdpl_bang_model" for r in filled)
