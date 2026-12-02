"""Vòng lặp agent: model tự quyết định trả lời luôn hay gọi tool nào.

state = AgentState(budget)
msgs = system (+ 43 chủ đề, ổn định để cache) + lịch sử + câu hỏi
lặp:
    out = llm.call(msgs, tools)
    có tool_calls: chạy từng tool (tính ngân sách), phát sự kiện, nối kết quả, lặp tiếp
    không có: đọc JSON câu trả lời, kiểm tra trích dẫn bằng code;
              sai thì báo lỗi cho model sửa (tối đa citation_retries lần), rồi render
hết ngân sách: yêu cầu model trả lời ngay bằng những gì đã đọc.
"""

from __future__ import annotations

import time
from collections.abc import Callable
from dataclasses import asdict
from functools import lru_cache
from pathlib import Path
from typing import Any

from agent.citations import (
    Draft,
    Point,
    check_citations,
    cited_ids,
    feedback,
    finalize,
    parse_answer,
    render_markdown,
)
from agent.llm import LLMError, QuotaExceeded, Unavailable, rate_wait_seconds
from agent.policies import AgentConfig, Budget
from agent.tools import (
    PROMPTS,
    AgentState,
    ToolContext,
    result_text,
    run_tool,
    summarize_result,
    tool_specs,
)
from agent.web import WebSearch
from engine.graph import Graph
from engine.store import Store

Emit = Callable[[str, dict[str, Any]], None]


@lru_cache(maxsize=8)
def _prompt_template(name: str) -> str:
    return (PROMPTS / f"{name}.md").read_text(encoding="utf-8")


def system_prompt(graph: Graph, cfg: AgentConfig) -> str:
    topics = "\n".join(
        f"- {tid}: {graph.title[tid]}"
        for tid in graph.children(None)
        if graph.kind.get(tid) == "chu_de"
    )
    return _prompt_template(cfg.prompt).format(chu_de=topics, data_as_of=cfg.data_as_of)


class Agent:
    def __init__(
        self,
        store: Store,
        graph: Graph,
        llm: Any,
        cfg: AgentConfig | None = None,
        expert: Any | None = None,
        web: WebSearch | None = None,
        embed: Any | None = None,
    ):
        self.store = store
        self.graph = graph
        self.llm = llm
        self.cfg = cfg or AgentConfig()
        self.expert = expert
        self.web = web
        self.embed = embed
        self.tools = [t for t in tool_specs() if t.name not in self.cfg.tat_tool]

    def answer(
        self,
        question: str,
        history: list[dict[str, str]] | None = None,
        emit: Emit | None = None,
    ) -> dict[str, Any]:
        t0 = time.monotonic()
        wait0 = rate_wait_seconds()
        emit = emit or (lambda name, data: None)
        question = question.strip()[: self.cfg.max_question_chars]
        state = AgentState(budget=Budget.from_config(self.cfg))
        ctx = ToolContext(
            self.store,
            self.graph,
            self.cfg,
            state,
            expert=self.expert,
            web=self.web,
            embed=self.embed,
            emit=emit,
        )
        msgs: list[dict[str, Any]] = [
            {"role": "system", "content": system_prompt(self.graph, self.cfg)}
        ]
        for turn in (history or [])[-self.cfg.history_turns :]:
            if turn.get("hoi"):
                msgs.append({"role": "user", "content": turn["hoi"]})
            if turn.get("dap"):
                msgs.append({"role": "assistant", "content": turn["dap"]})
        msgs.append({"role": "user", "content": question})

        steps: list[dict[str, Any]] = []
        models: dict[str, None] = {}  # các model đã trả lời (khác nhau khi chuyển sang dự phòng)
        switches = getattr(self.llm, "switches", None)
        n_switch = len(switches) if isinstance(switches, list) else 0
        retries = 0
        draft: Draft | None = None
        stop_reason: str | None = None
        error: str | None = None
        forced = False
        while True:
            reason = state.budget.exhausted()
            use_tools = reason is None and not forced
            if reason and not forced:
                stop_reason = reason
                forced = True
                msgs.append(
                    {
                        "role": "user",
                        "content": f"Dừng tra cứu ({reason}). Trả lời ngay bằng JSON theo định "
                        f"dạng, chỉ "
                        "dùng các điều đã đọc; nêu phần chưa tra được trong canh_bao.",
                    }
                )
            if not state.budget.can_call():
                break
            try:
                out = self.llm.call(
                    msgs, tools=self.tools if use_tools else None, json_mode=not use_tools
                )
            except QuotaExceeded as e:
                error = f"het_luot: {e}"
                break
            except Unavailable as e:  # 5xx hoặc lỗi mạng ở mọi model còn dùng được
                error = f"qua_tai: {e}"
                break
            except LLMError as e:
                error = f"loi_llm: {e}"
                break
            state.budget.charge_llm(out.tokens_in, out.tokens_out)
            models.setdefault(
                f"{out.provider or self.llm.provider}/{out.model or self.llm.model}", None
            )
            msgs.append(out.as_message())

            if out.tool_calls and use_tools:
                for call in out.tool_calls:
                    if state.budget.exhausted():
                        res, ms = {"loi": "đã hết ngân sách tra cứu"}, 0
                    else:
                        state.budget.charge_step()
                        emit("buoc", {"tool": call.name, "args": call.args})
                        res, ms = run_tool(ctx, call.name, call.args)
                    summary = summarize_result(call.name, res)
                    steps.append(
                        {"tool": call.name, "args": call.args, "tom_tat": summary, "ms": ms}
                    )
                    emit("buoc_xong", {"tool": call.name, "tom_tat": summary, "ms": ms})
                    msgs.append(
                        {
                            "role": "tool",
                            "tool_call_id": call.id,
                            "name": call.name,
                            "content": result_text(res, self.cfg.max_tool_result_chars),
                        }
                    )
                if state.clarify:
                    draft = Draft(
                        loai="hoi_lai",
                        cau_hoi_lai=state.clarify["cau_hoi"],
                        lua_chon=state.clarify["lua_chon"],
                    )
                    break
                continue

            parsed = parse_answer(out.text)
            if parsed is None:
                if retries < self.cfg.citation_retries and state.budget.can_call():
                    retries += 1
                    msgs.append(
                        {
                            "role": "user",
                            "content": "Không đọc được câu trả lời. Trả về đúng một đối tượng "
                            "JSON theo "
                            "định dạng đã nêu.",
                        }
                    )
                    continue
                # Không có JSON: giữ chữ như một ý chưa có căn cứ (finalize sẽ xử lý).
                parsed = Draft(y=[Point(out.text.strip())] if out.text.strip() else [])
            if parsed.loai == "hoi_lai" and not parsed.cau_hoi_lai:
                parsed.loai = "tra_loi"
            problems = check_citations(parsed, state.read_ids)
            if (
                problems
                and retries < self.cfg.citation_retries
                and not forced
                and state.budget.can_call()
            ):
                retries += 1
                hint = feedback(problems)
                unread = [i for i in state.seen if i not in state.read_ids][:5]
                if unread and not state.read_ids:
                    # Model nhỏ hay trả lời ngay sau khi tìm: chỉ rõ cần đọc điều nào.
                    hint += (
                        "\nGợi ý: gọi doc_dieu với các id đã tìm thấy: " + ", ".join(unread) + "."
                    )
                elif not state.seen and not state.read_ids:
                    hint += "\nGợi ý: chưa tra cứu gì; gọi tim_kiem với thuật ngữ pháp lý trước."
                msgs.append({"role": "user", "content": hint})
                continue
            draft = parsed
            break

        if draft is None:
            draft = Draft(
                y=[],
                canh_bao=[
                    "Không hoàn thành được câu trả lời" + (f" ({error})" if error else "") + "."
                ],
            )
        stale = {
            i: self.graph.is_stale(i).to_dict() for i in state.read_ids if i.startswith("dieu:")
        }
        final, notes = finalize(draft, state.read_ids, stale)
        if stop_reason:
            notes.append(f"Đã dừng tra cứu: {stop_reason}.")
        cite_meta = self._cite_meta(final, stale)
        markdown = render_markdown(final, cite_meta, notes, state.web_results)
        ms = int((time.monotonic() - t0) * 1000)
        # Thời gian chờ giới hạn lượt theo phút của nhà cung cấp, đã nằm trong ms.
        wait_ms = int((rate_wait_seconds() - wait0) * 1000)
        result = {
            "loai": final.loai,
            "y": [asdict(p) for p in final.y],
            "bang": asdict(final.bang) if final.bang else None,
            "canh_bao": final.canh_bao,
            "ghi_chu": notes,
            "cau_hoi_lai": final.cau_hoi_lai,
            "lua_chon": final.lua_chon,
            "trich_dan": list(cite_meta.values()),
            "nguon_web": state.web_results,
            "markdown": markdown,
            "buoc": steps,
            "da_xem": list(state.seen),
            "da_doc": list(state.read_ids),
            "ui": state.ui_events,
            "thong_ke": {**state.budget.to_dict(), "ms": ms, "cho_gioi_han_ms": wait_ms},
            "model": list(models)[-1] if models else f"{self.llm.provider}/{self.llm.model}",
            "cac_model": list(models),
            "chuyen_model": switches[n_switch:] if isinstance(switches, list) else [],
            "prompt": self.cfg.prompt,
            "loi": error,
        }
        for c in result["trich_dan"]:
            emit("trich_dan", c)
        return result

    def _cite_meta(
        self, final: Draft, stale: dict[str, dict[str, Any]]
    ) -> dict[str, dict[str, Any]]:
        meta: dict[str, dict[str, Any]] = {}
        for cid in cited_ids(final):
            if cid.startswith("dieu:"):
                n = self.store.node(cid) or {}
                st = stale.get(cid) or {}
                meta[cid] = {
                    "id": cid,
                    "loai": "dieu",
                    "ten": n.get("title", cid),
                    "duong_dan": n.get("path"),
                    "loi_thoi": st if st.get("co_the_loi_thoi") else None,
                }
            else:
                d = self.graph.docs.get(cid) or {}
                meta[cid] = {
                    "id": cid,
                    "loai": "van_ban",
                    "ten": " ".join(x for x in (d.get("loai"), d.get("so_hieu")) if x) or cid,
                    "duong_dan": d.get("title"),
                    "url": d.get("url"),
                    "loi_thoi": None,
                }
        return meta


def build_agent(
    cfg: dict[str, Any], store: Store, graph: Graph, logs: Any = None, cache: bool = False
) -> Agent:
    """Agent đầy đủ theo config: LLM chính (có dự phòng), chuyên gia, tìm web."""
    from agent.llm import LLMError as _E
    from agent.llm import get_embedder, get_llm

    llm = get_llm(cfg, "chinh", logs=logs, cache=cache)
    try:
        expert = get_llm(cfg, "chuyen_gia", logs=logs, cache=cache)
    except _E:
        expert = None
    gemini = None
    if llm.provider == "gemini":
        gemini = llm
    web = WebSearch(cfg, gemini=gemini, logs=logs)
    embed = None
    if store.meta().get("embed_model"):  # legal.db có vector (make embed): xếp lại theo nghĩa
        try:
            embed = get_embedder(cfg, query=True)
        except _E:
            embed = None
    agent_cfg = AgentConfig.from_config(cfg)
    return Agent(store, graph, llm, agent_cfg, expert=expert, web=web, embed=embed)


def deep_merge(base: dict[str, Any], over: dict[str, Any]) -> dict[str, Any]:
    """Gộp `over` vào bản sao của `base`: bảng gộp đệ quy, list và giá trị khác thay hẳn."""
    out = dict(base)
    for k, v in over.items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = deep_merge(out[k], v)
        else:
            out[k] = v
    return out


def load_config(path: Path | None = None) -> dict[str, Any]:
    """config.toml, ghi đè bằng `path` hoặc file trong biến CONFIG (ví dụ config.public.toml).

    File ghi đè chỉ cần chứa phần khác; đường dẫn tương đối tính từ thư mục gốc của repo.
    """
    import os
    import tomllib

    from ingest.download import DEFAULT_CONFIG

    with DEFAULT_CONFIG.open("rb") as f:
        cfg = tomllib.load(f)
    over = path or (Path(os.environ["CONFIG"]) if os.environ.get("CONFIG") else None)
    if over is None:
        return cfg
    if not over.is_absolute() and not over.exists():
        over = DEFAULT_CONFIG.parent / over
    if over.resolve() == DEFAULT_CONFIG.resolve():
        return cfg
    with over.open("rb") as f:
        return deep_merge(cfg, tomllib.load(f))
