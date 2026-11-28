"""pipeline/summarize_nodes.py với model giả."""

from __future__ import annotations

import json
from pathlib import Path

from pipeline.summarize_nodes import node_inputs, parse_summary, summarize


def test_parse_summary():
    ok = parse_summary(
        '{"tom_tat": "Phần này quy định về hợp đồng.", '
        '"tu_khoa": ["Hợp đồng", "ký hợp đồng", "hợp đồng"]}'
    )
    assert ok is None  # sau khi bỏ trùng chỉ còn 2 từ khóa: dưới 3
    good = parse_summary(
        '```json\n{"tom_tat": "Phần này quy định về giao kết hợp đồng.", '
        '"tu_khoa": ["hợp đồng", "ký hợp đồng", "giao kết"]}\n```'
    )
    assert good == {
        "tom_tat": "Quy định về giao kết hợp đồng.",
        "tu_khoa": ["hợp đồng", "ký hợp đồng", "giao kết"],
    }
    assert parse_summary("không phải json") is None
    assert parse_summary('{"tom_tat": "ngắn", "tu_khoa": ["a", "b", "c"]}') is None


def test_node_inputs(fixture_db: Path):
    items = list(node_inputs(fixture_db))
    assert [i.kind for i in items].count("de_muc") == 3
    assert [i.kind for i in items].count("chuong") == 4
    s1 = next(i for i in items if i.id == "dm:s1")
    assert "Các chương:" in s1.text and "Chương II - GIAO KẾT HỢP ĐỒNG" in s1.text
    s2 = next(i for i in items if i.id == "dm:s2")
    assert "Các điều:" in s2.text


def test_summarize_resumes(fixture_db: Path, tmp_path: Path):
    calls = []

    def fake(system: str, user: str) -> str:
        calls.append(user)
        if "Quản lý đất đai" in user and "Chương" not in user:
            return "sai dạng"
        return json.dumps(
            {"tom_tat": "Quy định về các việc trong phần này.", "tu_khoa": ["a b", "c d", "e f"]}
        )

    out = tmp_path / "s.jsonl"
    stats = summarize(fixture_db, out, fake, "fake", limit=2, log=lambda *_: None)
    assert stats == {"da_co": 0, "moi": 2, "loi": 0}
    stats = summarize(fixture_db, out, fake, "fake", log=lambda *_: None)
    assert stats["da_co"] == 2 and stats["moi"] + stats["loi"] == 5
    rows = [json.loads(x) for x in out.read_text(encoding="utf-8").splitlines()]
    assert len({r["id"] for r in rows}) == len(rows)
    assert all(r["model"] == "fake" and r["prompt"] == "tom_tat_nut_v1" for r in rows)
