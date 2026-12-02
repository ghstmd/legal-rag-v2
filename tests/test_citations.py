"""agent/citations.py: đọc JSON, kiểm tra trích dẫn, render."""

from __future__ import annotations

from agent.citations import Draft, Point, check_citations, finalize, parse_answer, render_markdown


def test_parse_answer_variants():
    d = parse_answer(
        '```json\n{"loai": "tra_loi", "y": [{"noi_dung": "A", "trich_dan": "dieu:x"}, "B"]}\n```'
    )
    assert d.loai == "tra_loi"
    assert [(p.noi_dung, p.trich_dan) for p in d.y] == [("A", ["dieu:x"]), ("B", [])]
    noisy = parse_answer(
        'Đây là câu trả lời: {"loai": "khac", "y": [{"noi_dung": "C", "chung": true}]} xong'
    )
    assert noisy.loai == "tra_loi" and noisy.y[0].chung
    assert parse_answer("không có json") is None
    ask = parse_answer(
        '{"loai": "hoi_lai", "cau_hoi_lai": "Bạn ký loại hợp đồng nào?", '
        '"lua_chon": ["xác định thời hạn"]}'
    )
    assert ask.loai == "hoi_lai" and ask.lua_chon == ["xác định thời hạn"]
    bullets = parse_answer(
        '{"y": [{"noi_dung": "- Không quá 180 ngày", "trich_dan": ["dieu:x"]}, '
        '"• B", "- -C", "-5%"]}'
    )
    assert [p.noi_dung for p in bullets.y] == ["Không quá 180 ngày", "B", "-C", "-5%"]


def test_check_citations():
    d = Draft(
        y=[
            Point("a", ["dieu:x"]),
            Point("b", ["dieu:y"]),
            Point("c"),
            Point("d", ["sai"]),
            Point("e", [], True),
        ]
    )
    kinds = [(p.kind, p.y_index) for p in check_citations(d, {"dieu:x": "dieu"})]
    assert kinds == [("id_chua_doc", 1), ("thieu_can_cu", 2), ("id_sai_dang", 3)]
    assert check_citations(Draft(loai="tu_choi", y=[Point("x")]), {}) == []


def test_finalize_and_render():
    d = Draft(
        y=[
            Point("Có căn cứ", ["dieu:x", "dieu:y"]),
            Point("Không căn cứ"),
            Point("Chung", [], True),
        ]
    )
    stale = {"dieu:x": {"co_the_loi_thoi": True, "ly_do": [{"so_hieu": "30/2024/QH15"}]}}
    final, notes = finalize(d, {"dieu:x": "dieu"}, stale)
    assert [p.noi_dung for p in final.y] == ["Có căn cứ", "Chung"]
    assert final.y[0].trich_dan == ["dieu:x"]
    assert notes == ["Đã bỏ 1 ý không có căn cứ đã đọc."]
    assert final.canh_bao == ["dieu:x: nội dung có thể đã thay đổi (xem 30/2024/QH15)"]
    md = render_markdown(
        final,
        {"dieu:x": {"ten": "Điều 1. Phạm vi"}},
        notes,
        [{"url": "https://a.vn", "tieu_de": "A"}],
    )
    assert "- Có căn cứ [1]" in md and "1. Điều 1. Phạm vi" in md
    assert "Nguồn web, chưa kiểm chứng" in md and "⚠" in md
    ask = render_markdown(Draft(loai="hoi_lai", cau_hoi_lai="Hỏi lại?", lua_chon=["A"]), {})
    assert ask == "Hỏi lại?\n- A"


TABLE_ANSWER = """{"loai": "tra_loi",
 "y": [{"noi_dung": "Thời hạn báo trước tùy loại hợp đồng.", "trich_dan": ["dieu:a"]}],
 "bang": {"cot": ["Loại hợp đồng", "Báo trước"],
          "hang": [{"o": ["Không xác định thời hạn", "45 ngày"], "trich_dan": ["dieu:a"]},
                   {"o": ["Từ 12 đến 36 tháng", "30 ngày"], "trich_dan": "dieu:b"},
                   {"o": ["Dưới 12 tháng", "3 ngày | làm việc", "thừa"], "trich_dan": []},
                   {"o": ["", ""], "trich_dan": ["dieu:a"]}]}}"""


def test_parse_table():
    d = parse_answer(TABLE_ANSWER)
    assert d is not None and d.bang is not None
    assert d.bang.cot == ["Loại hợp đồng", "Báo trước"]
    assert len(d.bang.hang) == 3  # hàng rỗng bị bỏ
    assert d.bang.hang[1].trich_dan == ["dieu:b"]  # chuỗi đơn thành danh sách
    assert d.bang.hang[2].o == ["Dưới 12 tháng", "3 ngày \\| làm việc"]  # cắt ô thừa, thoát |
    assert parse_answer('{"y": [], "bang": {"cot": ["Một cột"], "hang": []}}').bang is None
    assert parse_answer('{"y": [], "bang": "không phải bảng"}').bang is None


def test_table_citations_checked_and_rendered():
    from agent.citations import cited_ids

    d = parse_answer(TABLE_ANSWER)
    problems = check_citations(d, {"dieu:a"})
    assert [(p.kind, p.y_index, p.bang) for p in problems] == [
        ("id_chua_doc", 1, True),
        ("thieu_can_cu", 2, True),
    ]
    assert "Hàng 2 của bảng trích dieu:b" in problems[0].message()

    final, notes = finalize(d, {"dieu:a", "dieu:b"})
    assert [r.o[0] for r in final.bang.hang] == ["Không xác định thời hạn", "Từ 12 đến 36 tháng"]
    assert notes == ["Đã bỏ 1 hàng bảng không có căn cứ đã đọc."]
    assert cited_ids(final) == ["dieu:a", "dieu:b"]
    md = render_markdown(final, {"dieu:a": {"ten": "Điều 35"}, "dieu:b": {"ten": "Điều 36"}})
    assert "| Loại hợp đồng | Báo trước | Căn cứ |\n|---|---|---|" in md
    assert "| Từ 12 đến 36 tháng | 30 ngày | [2] |" in md
    assert md.index("| Loại hợp đồng") < md.index("**Căn cứ:**") and "2. Điều 36" in md

    # Bảng không còn hàng nào có căn cứ: bỏ cả bảng.
    final, notes = finalize(d, set())
    assert final.bang is None and final.y == []


def test_table_only_answer_is_not_empty():
    d = parse_answer(
        '{"y": [], "bang": {"cot": ["A", "B"], "hang": [{"o": ["x", "y"], '
        '"trich_dan": ["dieu:a"]}]}}'
    )
    final, _ = finalize(d, {"dieu:a"})
    md = render_markdown(final, {"dieu:a": {"ten": "Điều 1"}})
    assert "Chưa tìm được căn cứ" not in md and md.startswith("| A | B | Căn cứ |")
