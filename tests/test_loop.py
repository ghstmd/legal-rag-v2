"""agent/loop.py với FakeLLM: luồng tool → trả lời, sửa trích dẫn, hỏi lại, hết ngân sách."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from agent.llm import FakeLLM, LLMResponse, QuotaExceeded, ToolCall
from agent.loop import Agent, system_prompt
from agent.policies import AgentConfig
from engine.graph import Graph
from engine.store import Store


@pytest.fixture(scope="module")
def base(fixture_db: Path):
    store = Store(fixture_db)
    return store, Graph.load(store)


def call(name: str, **args) -> LLMResponse:
    return LLMResponse(tool_calls=[ToolCall(f"c_{name}", name, args)], tokens_in=100, tokens_out=10)


def final(obj: dict) -> LLMResponse:
    return LLMResponse(text=json.dumps(obj, ensure_ascii=False), tokens_in=100, tokens_out=20)


def test_system_prompt_lists_topics(base):
    _, graph = base
    p = system_prompt(graph, AgentConfig())
    assert "- cd:1: Dân sự" in p and "- cd:2: Đất đai" in p and "21/7/2026" in p
    assert '{"loai": "tra_loi"' in p


NO_KEM = AgentConfig(doc_kem=0)  # kịch bản gọi doc_dieu tường minh sau tim_kiem


def test_happy_path(base):
    store, graph = base
    llm = FakeLLM(
        [
            call("tim_kiem", query="giải thích từ ngữ hợp đồng"),
            call("doc_dieu", ids=["dieu:r02"]),
            final(
                {
                    "loai": "tra_loi",
                    "y": [
                        {
                            "noi_dung": "Hợp đồng là sự thỏa thuận giữa các bên.",
                            "trich_dan": ["dieu:r02"],
                        }
                    ],
                }
            ),
        ]
    )
    events = []
    res = Agent(store, graph, llm, NO_KEM).answer(
        "Hợp đồng là gì?", emit=lambda n, d: events.append(n)
    )
    assert res["loai"] == "tra_loi" and res["loi"] is None
    assert res["y"][0]["trich_dan"] == ["dieu:r02"]
    assert res["trich_dan"][0]["ten"] == "Điều 1.1.LQ.2. Giải thích từ ngữ"
    assert "[1]" in res["markdown"] and "**Căn cứ:**" in res["markdown"]
    assert res["da_xem"][0] == "dieu:r02" and res["da_doc"] == ["dieu:r02"]
    assert [s["tool"] for s in res["buoc"]] == ["tim_kiem", "doc_dieu"]
    assert res["thong_ke"]["llm_calls"] == 3 and res["thong_ke"]["buoc"] == 2
    assert res["thong_ke"]["cho_gioi_han_ms"] == 0
    assert events.count("buoc") == 2 and "trich_dan" in events
    # Tin nhắn tool nằm sau tin nhắn assistant có tool_calls tương ứng.
    roles = [m["role"] for m in llm.calls[-1]]
    assert roles[:2] == ["system", "user"] and roles[2:6] == [
        "assistant",
        "tool",
        "assistant",
        "tool",
    ]


def test_citation_retry_then_drop(base):
    store, graph = base
    llm = FakeLLM(
        [
            final({"y": [{"noi_dung": "Sai căn cứ", "trich_dan": ["dieu:r02"]}]}),  # chưa đọc r02
            call("doc_dieu", ids=["dieu:r01"]),
            final(
                {
                    "y": [
                        {"noi_dung": "Phạm vi", "trich_dan": ["dieu:r01"]},
                        {"noi_dung": "Bịa", "trich_dan": []},
                    ]
                }
            ),
        ]
    )
    res = Agent(store, graph, llm).answer("Luật thử nghiệm điều chỉnh gì?")
    assert "chưa đạt kiểm tra trích dẫn" in llm.calls[1][-1]["content"]
    assert [y["noi_dung"] for y in res["y"]] == ["Phạm vi"]
    assert res["ghi_chu"] == ["Đã bỏ 1 ý không có căn cứ đã đọc."]
    assert any("có thể đã thay đổi" in w for w in res["canh_bao"])  # r01 lỗi thời


def test_clarify_stops(base):
    store, graph = base
    llm = FakeLLM(
        [
            call(
                "hoi_lai",
                cau_hoi="Bạn làm việc bao lâu rồi?",
                lua_chon=["dưới 1 năm", "trên 1 năm"],
            )
        ]
    )
    res = Agent(store, graph, llm).answer("Tôi nghỉ việc thì được bao nhiêu tiền?")
    assert res["loai"] == "hoi_lai" and res["lua_chon"] == ["dưới 1 năm", "trên 1 năm"]
    assert res["markdown"].startswith("Bạn làm việc bao lâu rồi?")
    assert len(llm.calls) == 1


def test_refusal(base):
    store, graph = base
    llm = FakeLLM(
        [final({"loai": "tu_choi", "y": [{"noi_dung": "Câu hỏi ngoài phạm vi.", "chung": True}]})]
    )
    res = Agent(store, graph, llm).answer("Công thức nấu phở?")
    assert res["loai"] == "tu_choi" and res["y"][0]["noi_dung"] == "Câu hỏi ngoài phạm vi."


def test_budget_forces_answer(base):
    store, graph = base

    def fn(messages, tools):
        if tools is None:  # bị buộc trả lời: không còn tool
            return final({"y": [{"noi_dung": "Phạm vi", "trich_dan": ["dieu:r01"]}]})
        return call("doc_dieu", ids=["dieu:r01"])

    llm = FakeLLM(fn=fn)
    res = Agent(store, graph, llm, AgentConfig(max_steps=2)).answer("x")
    assert res["thong_ke"]["buoc"] == 2
    assert "Dừng tra cứu" in llm.calls[-1][-1]["content"]
    assert res["y"][0]["trich_dan"] == ["dieu:r01"]
    assert any("Đã dừng tra cứu" in n for n in res["ghi_chu"])


def test_quota_error_reported(base):
    store, graph = base

    def fn(messages, tools):
        raise QuotaExceeded("hết lượt")

    res = Agent(store, graph, FakeLLM(fn=fn)).answer("x")
    assert res["loi"].startswith("het_luot") and res["y"] == []
    assert "Chưa tìm được căn cứ" in res["markdown"]


def test_retry_hint_lists_unread_hits(base):
    store, graph = base
    llm = FakeLLM(
        [
            call("tim_kiem", query="giải thích từ ngữ hợp đồng"),
            final({"y": [{"noi_dung": "Chưa đọc", "trich_dan": []}]}),
            call("doc_dieu", ids=["dieu:r02"]),
            final({"y": [{"noi_dung": "Đã đọc", "trich_dan": ["dieu:r02"]}]}),
        ]
    )
    res = Agent(store, graph, llm, NO_KEM).answer("Hợp đồng là gì?")
    hint = llm.calls[2][-1]["content"]
    assert "Gợi ý: gọi doc_dieu" in hint and "dieu:r02" in hint
    assert res["y"][0]["trich_dan"] == ["dieu:r02"]


def test_search_reads_top_hits_along(base):
    store, graph = base
    llm = FakeLLM(
        [
            call("tim_kiem", query="giải thích từ ngữ hợp đồng"),
            final({"y": [{"noi_dung": "Hợp đồng là thỏa thuận.", "trich_dan": ["dieu:r02"]}]}),
        ]
    )
    res = Agent(store, graph, llm, AgentConfig(doc_kem=2)).answer("Hợp đồng là gì?")
    assert res["loai"] == "tra_loi" and res["da_doc"][0] == "dieu:r02" and len(res["da_doc"]) == 2
    assert res["y"][0]["trich_dan"] == ["dieu:r02"]


def test_answer_with_table(base):
    """Hàng trích điều chưa đọc bị bỏ sau một lần sửa; trích dẫn của bảng vào danh sách nguồn."""
    store, graph = base
    table = {
        "cot": ["Nội dung", "Quy định"],
        "hang": [
            {"o": ["Định nghĩa", "Thỏa thuận giữa các bên"], "trich_dan": ["dieu:r02"]},
            {"o": ["Khác", "Chưa đọc"], "trich_dan": ["dieu:r01"]},
        ],
    }
    answer = {"loai": "tra_loi", "y": [], "bang": table}
    llm = FakeLLM([call("doc_dieu", ids=["dieu:r02"]), final(answer), final(answer)])
    res = Agent(store, graph, llm, NO_KEM).answer("So sánh giúp tôi")
    assert [r["o"][0] for r in res["bang"]["hang"]] == ["Định nghĩa"]
    assert [c["id"] for c in res["trich_dan"]] == ["dieu:r02"]
    assert "| Định nghĩa | Thỏa thuận giữa các bên | [1] |" in res["markdown"]
    assert "Đã bỏ 1 hàng bảng" in res["markdown"]
