"""Chính sách của agent: ngân sách mỗi câu, giới hạn tool, ngưỡng dừng. Đọc từ config.toml [agent].

Dừng khi đã đủ căn cứ (model trả lời), khi đủ số bước, hoặc khi hết ngân sách token hay lượt gọi
LLM. Khi dừng vì giới hạn thì chỉ trả lời phần đã chắc và nói rõ phần chưa tra được.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


@dataclass(frozen=True)
class AgentConfig:
    max_steps: int = 8  # số lời gọi tool tối đa mỗi câu
    max_tokens_in: int = 60_000
    max_llm_calls: int = 12
    citation_retries: int = 1  # số lần cho model sửa khi trích dẫn sai
    max_doc_dieu_ids: int = 5
    max_chars_dieu: int = 4000  # nội dung mỗi điều đưa vào prompt
    max_chars_van_ban: int = 4000
    max_tool_result_chars: int = 16_000
    search_limit: int = 20
    xep_lai_top: int = 100  # số kết quả FTS xếp lại theo nghĩa trước khi lấy search_limit; 0 là tắt
    doc_kem: int = 3  # tim_kiem tự đọc (qua doc_dieu) bấy nhiêu kết quả đầu chưa đọc; 0 là tắt
    max_chars_doc_kem: int = 1500  # nội dung mỗi điều đọc kèm; dài hơn thì đánh dấu rut_gon
    tree_max_children: int = 120
    expert_max: int = 1
    web_max: int = 2
    max_question_chars: int = 2000
    history_turns: int = 3  # số lượt hỏi đáp trước đưa vào prompt
    prompt: str = "he_thong_v2"
    prompt_chuyen_gia: str = "chuyen_gia_v1"
    data_as_of: str = "21/7/2026"
    tat_tool: tuple[str, ...] = ()  # tool không đưa cho model (chế độ công khai: mo_van_ban_goc)

    @classmethod
    def from_config(cls, cfg: dict[str, Any]) -> AgentConfig:
        a = cfg.get("agent", {})
        known = set(cls.__dataclass_fields__)
        kw = {k: v for k, v in a.items() if k in known}
        if "tat_tool" in kw:
            kw["tat_tool"] = tuple(kw["tat_tool"])
        return cls(**kw)


@dataclass
class Budget:
    steps: int
    tokens_in: int
    llm_calls: int
    used_steps: int = 0
    used_tokens_in: int = 0
    used_tokens_out: int = 0
    used_calls: int = 0
    notes: list[str] = field(default_factory=list)

    @classmethod
    def from_config(cls, c: AgentConfig) -> Budget:
        return cls(steps=c.max_steps, tokens_in=c.max_tokens_in, llm_calls=c.max_llm_calls)

    def charge_llm(self, tokens_in: int, tokens_out: int) -> None:
        self.used_calls += 1
        self.used_tokens_in += tokens_in
        self.used_tokens_out += tokens_out

    def charge_step(self) -> None:
        self.used_steps += 1

    def exhausted(self) -> str | None:
        """Lý do hết ngân sách, hoặc None. Giữ lại 1 lượt gọi LLM để viết câu trả lời cuối."""
        if self.used_steps >= self.steps:
            return f"đã dùng đủ {self.steps} bước tra cứu"
        if self.used_tokens_in >= self.tokens_in:
            return f"đã dùng hết ngân sách {self.tokens_in} token đầu vào"
        if self.used_calls >= self.llm_calls - 1:
            return f"đã dùng gần hết {self.llm_calls} lượt gọi LLM"
        return None

    def can_call(self) -> bool:
        return self.used_calls < self.llm_calls

    def to_dict(self) -> dict[str, int]:
        return {
            "buoc": self.used_steps,
            "llm_calls": self.used_calls,
            "tokens_in": self.used_tokens_in,
            "tokens_out": self.used_tokens_out,
        }
