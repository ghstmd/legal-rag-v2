"""FastAPI phục vụ cả API lẫn frontend tĩnh (web/dist) trên localhost:8000, nên không cần CORS.

    uvicorn api.main:app --port 8000          # hoặc: make serve

Câu hỏi, các bước tool, câu trả lời và phản hồi ghi vào UserStore: Postgres nếu có `USER_DB_URL`
trong .env, không thì data/user.db. logs.db chỉ còn đếm lượt gọi LLM và cache. Câu hỏi quá hạn lưu
(`[user_db] han_luu_ngay`) được xóa lúc khởi động và mỗi 6 giờ.

Chế độ công khai (`[public] bat = true`, ví dụ `CONFIG=config.public.toml`): tắt /docs, chặn toàn
văn văn bản gốc, giới hạn số câu theo IP và theo ngân sách lượt Gemini cả ngày, Turnstile nếu có
khóa trong .env.
"""

from __future__ import annotations

import logging
import os
import re
import threading
import time
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, Literal

from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.responses import (
    HTMLResponse,
    JSONResponse,
    RedirectResponse,
    Response,
    StreamingResponse,
)
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from agent.llm import LLMError, load_dotenv, pacific_day
from agent.loop import build_agent, load_config
from agent.tools import _article_section
from api.admin import build_admin_router
from api.client_ip import IpHasher, client_ip, parse_networks
from api.quota import (
    HET_LUOT_NGAY,
    IpLimiter,
    SessionLimiter,
    basic_auth_credentials,
    check_basic_auth,
    gemini_remaining,
    llm_status,
)
from api.sse import stream
from api.turnstile import SessionGate, Verifier, siteverify, turnstile_keys
from engine.graph import Graph
from engine.search import search
from engine.store import LogStore, Store
from engine.userstore import UserStore, open_user_store
from eval.report_page import latest_reports

ROOT = Path(__file__).resolve().parent.parent
WEB_DIST = ROOT / "web" / "dist"
PURGE_EVERY = 6 * 3600  # giây
log = logging.getLogger("legal_rag.api")


class ChatTurn(BaseModel):
    hoi: str
    dap: str | None = None


class ChatRequest(BaseModel):
    cau_hoi: str = Field(min_length=1)
    session_id: str | None = None
    lich_su: list[ChatTurn] = Field(default_factory=list)
    turnstile: str | None = None  # token Turnstile, chỉ cần ở câu đầu của phiên


LyDo = Literal[
    "trich_dan_sai", "thieu_can_cu", "sai_noi_dung", "loi_thoi", "khong_hieu_cau_hoi", "khac"
]


class XoaHoiThoai(BaseModel):
    session_id: str = Field(min_length=1, max_length=100)


class Feedback(BaseModel):
    """👍/👎 cho một câu trả lời, hoặc báo một điều được trích là sai (`dieu_id`)."""

    query_id: int
    session_id: str = Field(min_length=1, max_length=100)
    dung: bool
    ly_do: list[LyDo] = Field(default_factory=list, max_length=6)
    ghi_chu: str | None = Field(default=None, max_length=2000)
    dieu_id: str | None = Field(default=None, max_length=64, pattern=r"^dieu:[0-9a-z]+$")


FALLBACK_HTML = """<!doctype html><html lang="vi"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1"><title>Legal RAG</title>
<style>body{font-family:system-ui,sans-serif;max-width:720px;margin:2rem auto;padding:0 16px}
</style>
</head><body><h1>Legal RAG v2</h1><p>Chưa build giao diện. Chạy <code>make setup</code> rồi
<code>cd web &amp;&amp; npm run build</code>. API vẫn chạy: xem <a href="/docs">/docs</a>.</p>
</body></html>"""


def _stale(graph: Graph, node_id: str) -> dict[str, Any] | None:
    st = graph.is_stale(node_id)
    return st.to_dict() if st.co_the_loi_thoi else None


def _semantic_status(agent: Any, meta: dict[str, str]) -> dict[str, Any]:
    """tim_kiem có xếp lại theo nghĩa không: cần vec_dieu trong legal.db và Ollama trả lời được.

    trang_thai: tat (không có vector hoặc [embed] trống), chua_dung (chưa tìm lần nào), ok, loi
    (lần gọi gần nhất lỗi: đang dùng thứ tự FTS).
    """
    embed = getattr(agent, "embed", None)
    if embed is None:
        state = "tat"
    else:
        state = {None: "chua_dung", True: "ok", False: "loi"}[getattr(embed, "last_ok", None)]
    return {"model": meta.get("embed_model"), "trang_thai": state}


def create_app(
    cfg: dict[str, Any] | None = None,
    store: Store | None = None,
    graph: Graph | None = None,
    logs: LogStore | None = None,
    agent: Any | None = None,
    web_dist: Path | None = WEB_DIST,
    clock: Callable[[], float] = time.monotonic,
    day: Callable[[], str] = pacific_day,
    turnstile: Verifier | None = None,
    users: UserStore | None = None,
) -> FastAPI:
    """`clock`, `day`, `turnstile` thay được trong test: đồng hồ bộ đếm, ngày, hàm kiểm token."""
    load_dotenv()
    cfg = cfg or load_config()
    if os.environ.get(
        "LLM_PROVIDER"
    ):  # đổi nhà cung cấp khi chạy server, ví dụ LLM_PROVIDER=ollama
        cfg.setdefault("llm", {})["provider"] = os.environ["LLM_PROVIDER"]
    paths = cfg.get("paths", {})
    store = store or Store(ROOT / paths.get("legal_db", "data/legal.db"))
    graph = graph or Graph.load(store)
    logs = logs or LogStore(ROOT / paths.get("logs_db", "data/logs.db"))
    users = users or open_user_store(cfg)
    han_luu = int(cfg.get("user_db", {}).get("han_luu_ngay", 90))
    api_cfg = cfg.get("api", {})
    agent_cfg = cfg.get("agent", {})
    max_q = int(agent_cfg.get("max_question_chars", 2000))
    creds = basic_auth_credentials()
    pub = cfg.get("public", {})
    public = bool(pub.get("bat"))
    # Giới hạn theo phiên: luôn bật khi công khai; chạy local thì chỉ bật khi có mật khẩu Basic.
    session_max = api_cfg.get("session_max_questions")
    limiter = SessionLimiter(int(session_max) if session_max and (creds or public) else None)
    trusted = parse_networks(pub.get("proxy_tin_cay", ["127.0.0.1/32", "::1/128"]))
    ip_limiter = IpLimiter(pub.get("ip_moi_phut"), pub.get("ip_moi_ngay"), clock=clock, day=day)
    fb_limiter = IpLimiter(pub.get("phan_hoi_moi_phut", 10), None, clock=clock, day=day)
    ip_hash = IpHasher(day=day)
    du_tru = int(pub.get("du_tru", 40))
    ts_keys = turnstile_keys()
    gate = SessionGate(turnstile or siteverify(ts_keys[1])) if (turnstile or ts_keys) else None
    admit_lock = threading.Lock()

    @asynccontextmanager
    async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
        stop = threading.Event()

        def purge_loop() -> None:
            while True:
                try:
                    res = users.purge(han_luu)
                    if any(res.values()):
                        log.info("dọn dữ liệu quá hạn %d ngày: %s", han_luu, res)
                except Exception:
                    log.exception("dọn dữ liệu quá hạn lỗi")
                if stop.wait(PURGE_EVERY):
                    return

        threading.Thread(target=purge_loop, name="don-du-lieu", daemon=True).start()
        yield
        stop.set()

    hidden = {"docs_url": None, "redoc_url": None, "openapi_url": None} if public else {}
    app = FastAPI(title="Legal RAG v2", version="0.1.0", lifespan=lifespan, **hidden)
    app.state.agent = agent
    app.state.agent_error = None

    def get_agent() -> Any:
        if app.state.agent is None:
            try:
                app.state.agent = build_agent(cfg, store, graph, logs=logs)
            except LLMError as e:
                app.state.agent_error = str(e)
                return None
        return app.state.agent

    if creds:

        @app.middleware("http")
        async def basic_auth(request: Request, call_next):
            # /quan-tri có mật khẩu riêng (ADMIN_USER, ADMIN_PASS).
            path = request.url.path
            if (
                path != "/health"
                and not path.startswith("/quan-tri")
                and not check_basic_auth(request.headers.get("authorization"), creds)
            ):
                return Response(
                    status_code=401, headers={"WWW-Authenticate": 'Basic realm="legal-rag"'}
                )
            return await call_next(request)

    # ----------------------------------------------------------------- hỏi đáp

    def refuse(status: int, ma: str, thong_bao: str, retry: int | None = None) -> HTTPException:
        headers = {"Retry-After": str(retry)} if retry else None
        return HTTPException(status, {"ma": ma, "thong_bao": thong_bao}, headers=headers)

    def admit(req: ChatRequest, ip: str) -> str:
        """Kiểm mọi giới hạn rồi mới trừ lượt, để câu bị từ chối không tốn lượt.

        Trả về IP đã băm (muối đổi mỗi ngày) để ghi vào phiên.
        """
        if gate is not None and not gate.check(req.session_id, req.turnstile, ip):
            raise refuse(403, "turnstile", "Chưa xác minh được. Tải lại trang rồi hỏi lại.")
        with admit_lock:
            key = ip_hash(ip)
            if public:
                left = gemini_remaining(cfg, logs)
                if left is not None and left < du_tru:
                    raise refuse(429, "het_luot_ngay", HET_LUOT_NGAY)
                blocked = ip_limiter.check(key)
                if blocked and blocked[0] == "qua_nhanh":
                    raise refuse(
                        429,
                        "qua_nhanh",
                        f"Bạn hỏi hơi nhanh, thử lại sau {blocked[1]} giây.",
                        retry=blocked[1],
                    )
                if blocked:
                    raise refuse(
                        429,
                        blocked[0],
                        f"Bạn đã hỏi đủ {ip_limiter.per_day} câu hôm nay. Hạn mức làm mới lúc "
                        "15:00 giờ Việt Nam.",
                    )
            if not limiter.can_take(req.session_id):
                raise refuse(429, "het_luot_phien", "Phiên này đã hết số câu hỏi cho phép.")
            limiter.take(req.session_id)
            if public:
                ip_limiter.record(key)
            return key

    @app.post("/api/chat", response_model=None)
    def chat(
        req: ChatRequest,
        request: Request,
        sse: bool = Query(True, alias="stream"),
    ) -> StreamingResponse | JSONResponse:
        """Mặc định trả SSE. `?stream=0`: chờ xong rồi trả một JSON (payload của ket_thuc kèm
        `buoc`), cho đường truyền đệm cả luồng SSE."""
        question = req.cau_hoi.strip()
        if len(question) > max_q:
            raise HTTPException(413, f"câu hỏi tối đa {max_q} ký tự")
        ip_bam = admit(req, client_ip(request, trusted))
        ag = get_agent()
        if ag is None:
            raise HTTPException(503, f"chưa cấu hình LLM: {app.state.agent_error}")
        history = [t.model_dump() for t in req.lich_su]

        def run(emit):
            return ag.answer(question, history=history, emit=emit)

        def finish(res: dict[str, Any]) -> dict[str, Any]:
            qid = users.log_query(
                question,
                {
                    k: res.get(k)
                    for k in (
                        "loai",
                        "y",
                        "bang",
                        "canh_bao",
                        "markdown",
                        "cac_model",
                        "chuyen_model",
                    )
                },
                res["buoc"],
                session=req.session_id,
                model=res["model"],
                prompt=res["prompt"],
                stats=res["thong_ke"],
                error=res["loi"],
                ip_bam=ip_bam,
            )
            return {
                "query_id": qid,
                "loai": res["loai"],
                "markdown": res["markdown"],
                "y": res["y"],
                "canh_bao": res["canh_bao"],
                "cau_hoi_lai": res["cau_hoi_lai"],
                "lua_chon": res["lua_chon"],
                "trich_dan": res["trich_dan"],
                "nguon_web": res["nguon_web"],
                "ui": res["ui"],
                "thong_ke": res["thong_ke"],
                "model": res["model"],
                "loi": res["loi"],
            }

        if not sse:
            try:
                res = run(lambda *_: None)
            except Exception as e:
                raise refuse(500, "loi", f"{type(e).__name__}: {e}") from None
            return JSONResponse({**finish(res), "buoc": res["buoc"]})

        return StreamingResponse(
            stream(run, finish),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
        )

    def limit_feedback(request: Request) -> None:
        """Chế độ công khai: phản hồi và xóa hội thoại chung giới hạn phan_hoi_moi_phut mỗi IP."""
        key = ip_hash(client_ip(request, trusted))
        with admit_lock:
            blocked = fb_limiter.check(key)
            if blocked:
                raise refuse(
                    429,
                    "qua_nhanh",
                    f"Bạn thao tác hơi nhanh, thử lại sau {blocked[1]} giây.",
                    retry=blocked[1],
                )
            fb_limiter.record(key)

    @app.post("/api/phan-hoi")
    def feedback(fb: Feedback, request: Request) -> dict[str, Any]:
        """Mỗi phiên một phản hồi cho mỗi câu hỏi (và mỗi điều): gửi lại thì cập nhật."""
        if public:
            limit_feedback(request)
        note = (fb.ghi_chu or "").strip() or None
        try:
            fid, updated = users.save_feedback(
                fb.query_id, fb.session_id, fb.dung, fb.ly_do, note, fb.dieu_id
            )
        except KeyError:
            raise refuse(404, "khong_co_cau_hoi", "Không tìm thấy câu hỏi này.") from None
        except PermissionError:
            raise refuse(
                403,
                "khac_phien",
                "Chỉ gửi được phản hồi trong tab trình duyệt đã hỏi câu này.",
            ) from None
        return {"id": fid, "cap_nhat": updated}

    @app.get("/api/luot")
    def usage(request: Request, session_id: str | None = None) -> dict[str, Any]:
        """Lượt còn lại cho người đang hỏi: theo IP (khi công khai), theo phiên, cả hệ thống."""
        per_min, per_day = ip_limiter.per_minute, ip_limiter.per_day
        used_min, used_day = ip_limiter.usage(ip_hash(client_ip(request, trusted)))
        left = gemini_remaining(cfg, logs)
        return {
            "cong_khai": public,
            "ip": {
                "phut": used_min if public else None,
                "gioi_han_phut": per_min if public else None,
                "hom_nay": used_day if public else None,
                "gioi_han_ngay": per_day if public else None,
            },
            "phien": {"da_dung": limiter.used(session_id), "gioi_han": limiter.max},
            "he_thong": {
                "con_lai": left,
                "du_tru": du_tru if public else None,
                "het": bool(public and left is not None and left < du_tru),
            },
            "lam_moi_luc": "15:00 giờ Việt Nam",
        }

    @app.post("/api/hoi-thoai/xoa")
    def delete_conversation(body: XoaHoiThoai, request: Request) -> dict[str, Any]:
        """Người dùng xóa một hội thoại: xóa mọi câu hỏi của phiên đó trên máy chủ.

        Mã phiên là UUID ngẫu nhiên chỉ trình duyệt của người hỏi biết, nên giữ mã là đủ quyền.
        """
        if public:
            limit_feedback(request)
        return {"xoa_cau_hoi": users.delete_session(body.session_id)}

    # ----------------------------------------------------------------- dữ liệu

    @app.get("/api/dieu/{node_id}")
    def dieu(node_id: str) -> dict[str, Any]:
        n = store.node(node_id)
        if n is None or n["kind"] != "dieu":
            raise HTTPException(404, "không có điều này")
        sources = []
        for doc_id, note in graph.sources(node_id):
            d = graph.docs.get(doc_id, {})
            sources.append(
                {
                    "id": doc_id,
                    "so_hieu": d.get("so_hieu"),
                    "loai": d.get("loai"),
                    "ten": d.get("title"),
                    "url": d.get("url"),
                    "vai_tro": note.get("vai_tro"),
                    "dieu": note.get("dieu"),
                }
            )
        related = [
            {
                "id": r.id,
                "ten": graph.title.get(r.id) or graph.docs.get(r.id, {}).get("so_hieu"),
                "dieu": r.note.get("dieu"),
            }
            for r in graph.related(node_id, ["LIEN_QUAN"])
        ]
        return {
            "id": n["id"],
            "ten": n["title"],
            "so_hieu": n["number"],
            "noi_dung": n["content"],
            "ghi_chu_nguon": n["source_note"],
            "url_phap_dien": n["source_url"],
            "breadcrumb": [{"id": a, "ten": graph.title[a]} for a in graph.ancestors(node_id)],
            "van_ban_nguon": sources,
            "lien_quan": related,
            "loi_thoi": _stale(graph, node_id),
        }

    @app.get("/api/cay/{node_id}")
    def cay(node_id: str) -> dict[str, Any]:
        nid = None if node_id in ("goc", "") else node_id
        if nid is not None and nid not in graph.kind:
            raise HTTPException(404, "không có nút này")
        return {
            "id": nid or "goc",
            "ten": graph.title.get(nid, "Bộ pháp điển") if nid else "Bộ pháp điển",
            "breadcrumb": [{"id": a, "ten": graph.title[a]} for a in graph.ancestors(nid)]
            if nid
            else [],
            "con": [
                {
                    "id": c["id"],
                    "loai": c["kind"],
                    "ten": c["title"],
                    "tom_tat": c["summary"],
                    "so_con": c["so_con"],
                }
                for c in store.children(nid)
            ],
        }

    @app.get("/api/van-ban/{doc_id}")
    def van_ban(doc_id: str) -> dict[str, Any]:
        d = store.document(doc_id)
        if d is None:
            raise HTTPException(404, "không có văn bản này")

        def brief(i: str) -> dict[str, Any]:
            doc = graph.docs.get(i, {})
            return {"id": i, "so_hieu": doc.get("so_hieu"), "loai": doc.get("loai")}

        return {
            **{k: v for k, v in d.items() if k != "do_dai"},
            "co_toan_van": bool(d.get("do_dai")) and not public,
            "nguon": "thuvienphapluat.vn",
            "bi_tac_dong_boi": [
                {**brief(e.src), "loai_canh": e.type} for e in graph.amended_by(doc_id)
            ],
            "tac_dong_toi": [{**brief(e.dst), "loai_canh": e.type} for e in graph.amends(doc_id)],
        }

    @app.get("/api/van-ban/{doc_id}/toan-van")
    def toan_van(doc_id: str, dieu: str | None = None) -> dict[str, Any]:
        if public:  # toàn văn thuộc bản quyền thuvienphapluat.vn: chỉ đưa liên kết bản gốc
            raise refuse(
                403,
                "khong_cong_khai",
                "Bản công khai không hiển thị toàn văn; xem bản gốc qua liên kết.",
            )
        text = store.document_text(doc_id)
        if text is None:
            raise HTTPException(404, "không có văn bản này")
        positions = {
            m.group(1): m.start()
            for m in re.finditer(r"(?:^|\n)\s*Điều\s+(\d+[a-zđ]?)\s*[.:]", text)
        }
        out: dict[str, Any] = {"id": doc_id, "noi_dung_md": text, "vi_tri_dieu": positions}
        if dieu:
            out["dieu"] = _article_section(text, dieu)
        return out

    @app.get("/api/tim-kiem")
    def tim_kiem(q: str, so_luong: int = 20) -> dict[str, Any]:
        hits = search(store, q[:max_q], limit=max(1, min(so_luong, 50)), graph=graph)
        return {"ket_qua": [h.to_dict() for h in hits]}

    @app.get("/api/eval")
    def eval_reports() -> dict[str, Any]:
        return {
            k: {kk: vv for kk, vv in v.items() if kk != "_file"}
            for k, v in latest_reports().items()
        }

    @app.get("/health")
    def health() -> dict[str, Any]:
        meta = store.meta()
        return {
            "trang_thai": "ok",
            "du_lieu_tinh_den": agent_cfg.get("data_as_of", "21/7/2026"),
            "nguon": "Bộ pháp điển (Bộ Tư pháp); văn bản gốc từ thuvienphapluat.vn",
            "schema_version": meta.get("schema_version"),
            "hf_revision_phapdien": meta.get("hf_revision_phapdien"),
            "hf_revision_vbpl": meta.get("hf_revision_vbpl"),
            "llm": llm_status(cfg, logs),
            "llm_san_sang": get_agent() is not None,
            "xep_lai_theo_nghia": _semantic_status(get_agent(), meta),
            "cong_khai": public,
            "luu_nguoi_dung": users.kind,
            "turnstile_site_key": ts_keys[0] if (gate is not None and ts_keys) else None,
        }

    @app.get("/quyen-rieng-tu", include_in_schema=False)
    def privacy() -> RedirectResponse:
        return RedirectResponse("/#quyen-rieng-tu", status_code=307)

    app.include_router(build_admin_router(users, logs, trusted))

    # ----------------------------------------------------------------- frontend

    if web_dist is not None and (web_dist / "index.html").exists():
        app.mount("/", StaticFiles(directory=web_dist, html=True), name="web")
    else:

        @app.get("/", response_class=HTMLResponse)
        def index() -> str:
            return FALLBACK_HTML

    @app.exception_handler(FileNotFoundError)
    def not_found(_req: Request, exc: FileNotFoundError) -> JSONResponse:
        return JSONResponse({"detail": str(exc)}, status_code=500)

    return app


def __getattr__(name: str) -> Any:
    # `uvicorn api.main:app`: tạo app khi được hỏi tới, để import module (test) không mở DB thật.
    if name == "app":
        globals()["app"] = create_app()
        return globals()["app"]
    raise AttributeError(name)
