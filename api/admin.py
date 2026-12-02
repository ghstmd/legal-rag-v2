"""Trang quản trị `/quan-tri`: phân loại phản hồi, thống kê, xóa câu hỏi khi người dùng xin xóa.

Bật khi `.env` có `ADMIN_USER` và `ADMIN_PASS`. Đăng nhập bằng form ở `/quan-tri/dang-nhap`:
- cookie phiên ký HMAC với khóa ngẫu nhiên trong RAM (khởi động lại server thì đăng nhập lại),
  HttpOnly, SameSite=Strict, hết hạn sau 8 giờ;
- tối đa 5 lần thử mỗi phút mỗi IP.

Request nào mang header `Tailscale-Funnel-Request` (đi qua Funnel, tức là từ Internet) đều nhận 404,
nên trang chỉ mở được trên máy chủ hoặc trong tailnet. HTML render ở server, không nằm trong bundle
giao diện.
"""

from __future__ import annotations

import hashlib
import hmac
import html
import json
import secrets
import time
from collections import Counter
from collections.abc import Callable, Sequence
from datetime import UTC, date, datetime, timedelta, timezone
from typing import Any
from urllib.parse import parse_qs, quote, urlencode, urlparse

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse

from agent.llm import pacific_day
from api.client_ip import FUNNEL_HEADER, client_ip, from_trusted_proxy
from api.quota import IpLimiter, basic_auth_credentials
from engine.store import LogStore
from engine.userstore import LY_DO, TRANG_THAI, UserStore

VN = timezone(timedelta(hours=7))  # Việt Nam không đổi giờ theo mùa
PAGE = 50

LY_DO_NHAN = {
    "trich_dan_sai": "Trích dẫn sai",
    "thieu_can_cu": "Thiếu căn cứ",
    "sai_noi_dung": "Sai nội dung",
    "loi_thoi": "Lỗi thời",
    "khong_hieu_cau_hoi": "Không hiểu câu hỏi",
    "khac": "Khác",
}
TRANG_THAI_NHAN = {
    "moi": "Mới",
    "da_xem": "Đã xem",
    "dua_vao_eval": "Đưa vào eval",
    "bo_qua": "Bỏ qua",
}

CSS = """
body{font:15px/1.5 system-ui,sans-serif;margin:0;color:#1d2433;background:#f6f7f9}
main{max-width:1100px;margin:0 auto;padding:16px}
nav a{margin-right:16px}
h1{font-size:22px} h2{font-size:18px;margin-top:28px}
table{border-collapse:collapse;width:100%;background:#fff}
th,td{border-bottom:1px solid #e3e6ea;padding:6px 8px;text-align:left;vertical-align:top}
th{background:#eef1f4;font-weight:600}
.muted{color:#667085} .small{font-size:13px}
.ok{color:#137333} .bad{color:#b3261e}
.cards{display:flex;gap:12px;flex-wrap:wrap}
.card{background:#fff;border:1px solid #e3e6ea;border-radius:8px;padding:10px 14px;min-width:150px}
.card b{display:block;font-size:22px}
pre{white-space:pre-wrap;font:inherit;background:#fff;border:1px solid #e3e6ea;padding:10px;
border-radius:6px}
code{font-family:inherit}
form.inline{display:inline-flex;gap:4px}
form.login{display:flex;flex-direction:column;gap:12px;max-width:320px;background:#fff;
border:1px solid #e3e6ea;border-radius:8px;padding:16px}
form.login input{width:100%;box-sizing:border-box;padding:6px 8px;font:inherit}
main.center{min-height:100vh;box-sizing:border-box;display:flex;flex-direction:column;
align-items:center;justify-content:center}
main.center form.login{width:100%}
.bar{display:inline-block;height:10px;background:#5b7fd6;vertical-align:middle}
.filters{display:flex;gap:8px;align-items:end;flex-wrap:wrap;margin:8px 0}
button.danger{color:#b3261e}
"""


def _e(v: Any) -> str:
    return html.escape("" if v is None else str(v))


def _json(v: Any) -> str:
    return json.dumps(v, ensure_ascii=False)


def _cut(text: str | None, n: int = 120) -> str:
    t = (text or "").replace("\n", " ")
    return t if len(t) <= n else t[: n - 1] + "…"


def _vn(ts: str | None) -> str:
    if not ts:
        return ""
    return datetime.fromisoformat(ts).astimezone(VN).strftime("%d/%m/%Y %H:%M")


COOKIE = "qt_phien"
SESSION_TTL = 8 * 3600  # giây


class AdminSessions:
    """Phiên quản trị: "<hết hạn>.<HMAC>" với khóa ngẫu nhiên chỉ nằm trong RAM."""

    def __init__(self, clock: Callable[[], float] = time.time):
        self._key = secrets.token_bytes(32)
        self._clock = clock

    def _sig(self, exp: str) -> str:
        return hmac.new(self._key, exp.encode(), hashlib.sha256).hexdigest()

    def issue(self) -> str:
        exp = str(int(self._clock() + SESSION_TTL))
        return f"{exp}.{self._sig(exp)}"

    def valid(self, token: str | None) -> bool:
        exp, _, sig = (token or "").partition(".")
        if not exp.isdigit() or not hmac.compare_digest(sig, self._sig(exp)):
            return False
        return int(exp) > self._clock()


def _page(title: str, body: str, nav: bool = True, center: bool = False) -> HTMLResponse:
    nav_html = (
        '<nav><a href="/quan-tri">Phản hồi</a><a href="/quan-tri/tim">Tìm và xóa câu hỏi</a>'
        '<a href="/">Về trang hỏi đáp</a>'
        '<form class="inline" method="post" action="/quan-tri/dang-xuat" style="float:right">'
        "<button>Đăng xuất</button></form></nav>"
        if nav
        else ""
    )
    doc = (
        f'<!doctype html><html lang="vi"><head><meta charset="utf-8"><meta name="viewport" '
        f'content="width=device-width, initial-scale=1"><meta name="robots" content="noindex">'
        f"<title>{_e(title)} · Quản trị</title><style>{CSS}</style></head><body>"
        f"<main{' class="center"' if center else ''}>{nav_html}"
        f"<h1>{_e(title)}</h1>{body}</main></body></html>"
    )
    return HTMLResponse(doc, headers={"Cache-Control": "no-store"})


def thong_ke(
    users: UserStore,
    logs: LogStore,
    days: int = 14,
    now: datetime | None = None,
    today_pacific: str | None = None,
) -> dict[str, Any]:
    """Số câu mỗi ngày (giờ Việt Nam), tỷ lệ 👍, lý do hay gặp, lượt Gemini 7 ngày gần nhất."""
    now = now or datetime.now(UTC)
    start = (now.astimezone(VN) - timedelta(days=days - 1)).replace(
        hour=0, minute=0, second=0, microsecond=0
    )
    act = users.recent_activity(start)
    per_day = Counter(t.astimezone(VN).date() for t in act["cau_hoi"])
    ngay = [start.date() + timedelta(days=i) for i in range(days)]
    answer_fb = [d for d, _, dieu in act["phan_hoi"] if dieu is None]
    reasons = Counter(r for _, ly, _ in act["phan_hoi"] for r in ly)
    p_day = date.fromisoformat(today_pacific or pacific_day())
    week = [(p_day - timedelta(days=i)).isoformat() for i in range(6, -1, -1)]
    rows = logs.usage_rows(week)
    gemini = [(d, sum(r[3] for r in rows if r[0] == d and r[1] == "gemini")) for d in week]
    return {
        "cau_hoi_theo_ngay": [(d.isoformat(), per_day.get(d, 0)) for d in ngay],
        "so_cau_hoi": len(act["cau_hoi"]),
        "so_phan_hoi": len(act["phan_hoi"]),
        "ti_le_dung": (sum(answer_fb) / len(answer_fb)) if answer_fb else None,
        "bao_trich_dan_sai": sum(1 for _, _, dieu in act["phan_hoi"] if dieu is not None),
        "ly_do": reasons.most_common(),
        "gemini_theo_ngay": gemini,
        "llm_theo_ngay": rows,
        "moi_cau": _per_question(act["so_lieu"]),
    }


def _pct(xs: list[int], q: float) -> int | None:
    if not xs:
        return None
    xs = sorted(xs)
    return xs[min(len(xs) - 1, int(q * len(xs)))]


def _per_question(rows: list[tuple[Any, ...]]) -> dict[str, Any]:
    """Trung bình lượt LLM, token và phân vị thời gian trả lời mỗi câu (bỏ ô thiếu số liệu)."""

    def avg(i: int) -> float | None:
        xs = [r[i] for r in rows if r[i] is not None]
        return sum(xs) / len(xs) if xs else None

    ms = [r[3] for r in rows if r[3] is not None]
    return {
        "lan_goi_tb": avg(0),
        "token_vao_tb": avg(1),
        "token_ra_tb": avg(2),
        "p50_ms": _pct(ms, 0.5),
        "p95_ms": _pct(ms, 0.95),
    }


def _num(v: float | None, decimals: int = 0) -> str:
    """Số kiểu Việt Nam: 12.345 và 3,5."""
    if v is None:
        return "–"
    if decimals:
        return f"{v:.{decimals}f}".replace(".", ",")
    return f"{v:,.0f}".replace(",", ".")


def _bars(rows: list[tuple[str, int]], label: Callable[[str], str]) -> str:
    top = max((n for _, n in rows), default=0) or 1
    cells = "".join(
        f"<tr><td>{_e(label(k))}</td><td>{n}</td>"
        f'<td><span class="bar" style="width:{int(240 * n / top)}px"></span></td></tr>'
        for k, n in rows
    )
    return f"<table><tbody>{cells}</tbody></table>"


def _status_form(fid: int, current: str, back: str) -> str:
    opts = "".join(
        f'<option value="{s}"{" selected" if s == current else ""}>{TRANG_THAI_NHAN[s]}</option>'
        for s in TRANG_THAI
    )
    return (
        f'<form class="inline" method="post" action="/quan-tri/phan-hoi/{fid}/trang-thai">'
        f'<input type="hidden" name="quay_lai" value="{_e(back)}">'
        f'<select name="trang_thai" aria-label="Trạng thái">{opts}</select>'
        "<button>Lưu</button></form>"
    )


def _feedback_cells(f: dict[str, Any]) -> str:
    verdict = '<span class="ok">👍 đúng</span>' if f["dung"] else '<span class="bad">👎 sai</span>'
    reasons = ", ".join(LY_DO_NHAN.get(r, r) for r in f["ly_do"])
    when = _vn(f["tao_luc"]) + (
        f'<br><span class="muted small">sửa {_vn(f["cap_nhat_luc"])}</span>'
        if f.get("cap_nhat_luc")
        else ""
    )
    return (
        f"<td>{when}</td><td>{verdict}</td><td>{_e(reasons)}</td>"
        f"<td>{_e(f['dieu_id'] or '')}</td><td>{_e(_cut(f['ghi_chu'], 200))}</td>"
    )


def _delete_form(qid: int) -> str:
    return (
        f'<form class="inline" method="post" action="/quan-tri/cau-hoi/{qid}/xoa" '
        "onsubmit=\"return confirm('Xóa hẳn câu hỏi này cùng các bước và phản hồi?')\">"
        '<button class="danger">Xóa</button></form>'
    )


async def _form(request: Request) -> dict[str, str]:
    body = (await request.body()).decode("utf-8", errors="replace")
    return {k: v[0] for k, v in parse_qs(body).items()}


def _safe_back(url: str | None) -> str:
    return url if url and url.startswith("/quan-tri") and not url.startswith("//") else "/quan-tri"


LOGIN_FORM = """<form class="login" method="post" action="/quan-tri/dang-nhap">
<input type="hidden" name="tiep" value="{tiep}">
<label>Tên đăng nhập<br><input name="ten" autocomplete="username" required autofocus></label>
<label>Mật khẩu<br><input name="mat_khau" type="password" autocomplete="current-password" required>
</label><button>Đăng nhập</button></form>"""


def build_admin_router(
    users: UserStore,
    logs: LogStore,
    trusted: Sequence[Any] = (),
    sessions: AdminSessions | None = None,
    clock: Callable[[], float] = time.monotonic,
) -> APIRouter:
    sessions = sessions or AdminSessions()
    attempts = IpLimiter(5, None, clock=clock)

    def base_guard(request: Request) -> None:
        # Đi qua Funnel (header do Tailscale đặt, client không tự gửi được) hoặc chưa đặt mật khẩu:
        # coi như không có trang này.
        if basic_auth_credentials("ADMIN_USER", "ADMIN_PASS") is None:
            raise HTTPException(404)
        if FUNNEL_HEADER in request.headers:
            raise HTTPException(404)
        if request.method == "POST":
            # Chặn form từ trang khác (cookie SameSite=Strict đã chặn phần lớn, kiểm thêm nguồn).
            src = request.headers.get("origin") or request.headers.get("referer") or ""
            hosts = {request.headers.get("host"), request.headers.get("x-forwarded-host")}
            if urlparse(src).netloc not in hosts - {None}:
                raise HTTPException(403, "yêu cầu không đến từ trang quản trị")

    def guard(request: Request) -> None:
        base_guard(request)
        if not sessions.valid(request.cookies.get(COOKIE)):
            if request.method == "GET":
                target = request.url.path + (f"?{request.url.query}" if request.url.query else "")
                raise HTTPException(
                    303, headers={"Location": f"/quan-tri/dang-nhap?tiep={quote(target)}"}
                )
            raise HTTPException(401, "chưa đăng nhập")

    def https(request: Request) -> bool:
        return request.url.scheme == "https" or request.headers.get("x-forwarded-proto") == "https"

    login = APIRouter(
        prefix="/quan-tri", dependencies=[Depends(base_guard)], include_in_schema=False
    )

    @login.get("/dang-nhap")
    def login_page(tiep: str | None = None, loi: str | None = None) -> HTMLResponse:
        msg = f'<p class="bad">{_e(loi)}</p>' if loi else ""
        return _page(
            "Đăng nhập", msg + LOGIN_FORM.format(tiep=_e(_safe_back(tiep))), nav=False, center=True
        )

    @login.post("/dang-nhap")
    async def do_login(request: Request) -> RedirectResponse:
        key = client_ip(request, trusted)
        if attempts.check(key):
            raise HTTPException(429, "thử quá nhiều lần, chờ một phút")
        attempts.record(key)
        form = await _form(request)
        creds = basic_auth_credentials("ADMIN_USER", "ADMIN_PASS") or ("", "")
        ok = hmac.compare_digest(form.get("ten", ""), creds[0]) & hmac.compare_digest(
            form.get("mat_khau", ""), creds[1]
        )
        tiep = _safe_back(form.get("tiep"))
        if not ok:
            q = urlencode({"tiep": tiep, "loi": "Sai tên đăng nhập hoặc mật khẩu."})
            return RedirectResponse(f"/quan-tri/dang-nhap?{q}", status_code=303)
        res = RedirectResponse(tiep, status_code=303)
        res.set_cookie(
            COOKIE,
            sessions.issue(),
            max_age=SESSION_TTL,
            path="/quan-tri",
            httponly=True,
            samesite="strict",
            secure=https(request),
        )
        return res

    @login.post("/dang-xuat")
    def logout() -> RedirectResponse:
        res = RedirectResponse("/quan-tri/dang-nhap", status_code=303)
        res.delete_cookie(COOKIE, path="/quan-tri")
        return res

    r = APIRouter(prefix="/quan-tri", dependencies=[Depends(guard)], include_in_schema=False)

    @r.get("")
    def index(
        request: Request,
        ly_do: str | None = None,
        trang_thai: str | None = None,
        trang: int = 1,
    ) -> HTMLResponse:
        ly_do = ly_do if ly_do in LY_DO else None
        trang_thai = trang_thai if trang_thai in TRANG_THAI else None
        trang = max(1, trang)
        st = thong_ke(users, logs)
        rows, total = users.list_feedback(ly_do, trang_thai, PAGE, (trang - 1) * PAGE)
        rate = "chưa có" if st["ti_le_dung"] is None else f"{st['ti_le_dung']:.0%}"
        cards = (
            '<div class="cards">'
            f'<div class="card"><b>{st["so_cau_hoi"]}</b>câu hỏi (14 ngày)</div>'
            f'<div class="card"><b>{st["so_phan_hoi"]}</b>phản hồi (14 ngày)</div>'
            f'<div class="card"><b>{rate}</b>tỷ lệ 👍 trên câu trả lời</div>'
            f'<div class="card"><b>{st["bao_trich_dan_sai"]}</b>báo trích dẫn sai</div>'
            "</div>"
        )
        days = _bars(st["cau_hoi_theo_ngay"], lambda d: datetime.fromisoformat(d).strftime("%d/%m"))
        reasons = (
            _bars(st["ly_do"], lambda k: LY_DO_NHAN.get(k, k))
            if st["ly_do"]
            else '<p class="muted">Chưa có.</p>'
        )
        gemini = _bars(st["gemini_theo_ngay"], lambda d: d)
        mc = st["moi_cau"]

        def secs(ms: int | None) -> str:
            return "–" if ms is None else f"{ms / 1000:.1f} s".replace(".", ",")

        per_q = (
            '<div class="cards">'
            f'<div class="card"><b>{_num(mc["lan_goi_tb"], 1)}</b>lượt LLM mỗi câu</div>'
            f'<div class="card"><b>{_num(mc["token_vao_tb"])}</b>token vào mỗi câu</div>'
            f'<div class="card"><b>{_num(mc["token_ra_tb"])}</b>token ra mỗi câu</div>'
            f'<div class="card"><b>{secs(mc["p50_ms"])} / {secs(mc["p95_ms"])}</b>'
            "p50 / p95 trả lời</div>"
            "</div>"
        )
        llm_rows = "".join(
            f"<tr><td>{_e(d)}</td><td>{_e(pv)}</td><td>{_e(m)}</td><td>{_num(c)}</td>"
            f"<td>{_num(ti)}</td><td>{_num(to)}</td></tr>"
            for d, pv, m, c, ti, to in st["llm_theo_ngay"]
        )
        llm_table = (
            "<table><thead><tr><th>Ngày (giờ Thái Bình Dương)</th><th>Nhà cung cấp</th>"
            "<th>Model</th><th>Lượt</th><th>Token vào</th><th>Token ra</th></tr></thead>"
            f"<tbody>{llm_rows}</tbody></table>"
            if llm_rows
            else '<p class="muted">Chưa có lượt gọi nào.</p>'
        )
        sel_ly = "".join(
            f'<option value="{k}"{" selected" if k == ly_do else ""}>{v}</option>'
            for k, v in LY_DO_NHAN.items()
        )
        sel_tt = "".join(
            f'<option value="{k}"{" selected" if k == trang_thai else ""}>{v}</option>'
            for k, v in TRANG_THAI_NHAN.items()
        )
        filters = (
            '<form class="filters" method="get" action="/quan-tri">'
            f'<label>Lý do<br><select name="ly_do"><option value="">Tất cả</option>{sel_ly}'
            "</select></label>"
            f'<label>Trạng thái<br><select name="trang_thai"><option value="">Tất cả</option>'
            f"{sel_tt}</select></label><button>Lọc</button></form>"
        )
        query = {k: v for k, v in (("ly_do", ly_do), ("trang_thai", trang_thai)) if v}
        back = "/quan-tri" + (f"?{urlencode({**query, 'trang': trang})}" if query else "")
        body_rows = "".join(
            "<tr>"
            f"<td>{f['id']}</td>{_feedback_cells(f)}"
            + (
                f'<td><a href="/quan-tri/cau-hoi/{f["cau_hoi_id"]}">'
                f"{_e(_cut(f['cau_hoi']) or '(đã xóa nội dung)')}</a></td>"
                if f["cau_hoi_id"]
                else '<td class="muted">không gắn câu hỏi</td>'
            )
            + f"<td>{_status_form(f['id'], f['trang_thai'], back)}</td></tr>"
            for f in rows
        )
        pages = ""
        if total > PAGE:
            last = (total + PAGE - 1) // PAGE
            links = []
            if trang > 1:
                links.append(f'<a href="?{urlencode({**query, "trang": trang - 1})}">‹ Trước</a>')
            links.append(f"trang {trang}/{last}")
            if trang < last:
                links.append(f'<a href="?{urlencode({**query, "trang": trang + 1})}">Sau ›</a>')
            pages = f"<p>{' · '.join(links)}</p>"
        table = (
            "<table><thead><tr><th>#</th><th>Lúc</th><th>Đánh giá</th><th>Lý do</th><th>Điều</th>"
            "<th>Ghi chú</th><th>Câu hỏi</th><th>Trạng thái</th></tr></thead>"
            f"<tbody>{body_rows}</tbody></table>"
            if rows
            else '<p class="muted">Không có phản hồi nào khớp.</p>'
        )
        peer = request.client.host if request.client else "?"
        ok = from_trusted_proxy(request, trusted)
        conn = f'<p class="small muted">Kết nối này tới từ {_e(peer)}: ' + (
            "nằm trong proxy_tin_cay, IP người gọi qua Funnel được đọc đúng.</p>"
            if ok
            else '<span class="bad">không nằm trong proxy_tin_cay</span>. Nếu Funnel proxy '
            "tới đây qua địa chỉ này thì mọi người dùng bị đếm chung một IP: thêm nó vào "
            "[public] proxy_tin_cay.</p>"
        )
        body = (
            f"{conn}{cards}<h2>Phản hồi ({total})</h2>{filters}{table}{pages}"
            f"<h2>Câu hỏi mỗi ngày (giờ Việt Nam)</h2>{days}"
            f"<h2>Lý do hay gặp (14 ngày)</h2>{reasons}"
            f"<h2>Lượt Gemini đã dùng (ngày theo giờ Thái Bình Dương)</h2>{gemini}"
            f"<h2>Mỗi câu hỏi (14 ngày)</h2>{per_q}"
            f"<h2>Lượt gọi và token theo model (7 ngày)</h2>{llm_table}"
        )
        return _page("Phản hồi", body)

    @r.get("/cau-hoi/{qid}")
    def detail(qid: int) -> HTMLResponse:
        q = users.get_query(qid)
        if q is None:
            raise HTTPException(404, "không có câu hỏi này")
        ans = q["tra_loi"] or {}
        steps = "".join(
            f"<tr><td>{b['n']}</td><td>{_e(b['tool'])}</td>"
            f'<td class="small"><code>{_e(_json(b["tham_so"]))}</code></td>'
            f"<td>{_e(b['ket_qua_tom_tat'])}</td><td>{_e(b['ms'])}</td></tr>"
            for b in q["buoc"]
        )
        back = f"/quan-tri/cau-hoi/{qid}"
        fbs = "".join(
            f"<tr><td>{f['id']}</td>{_feedback_cells(f)}"
            f"<td>{_status_form(f['id'], f['trang_thai'], back)}</td></tr>"
            for f in q["phan_hoi"]
        )
        meta = (
            f"{_vn(q['tao_luc'])} · {_e(q['model'])} · prompt {_e(q['prompt'])} · "
            f"{_e(q['so_lan_goi'])} lượt LLM · {_e(q['ms'])} ms"
        )
        body = (
            f'<p class="muted">{meta}</p>'
            + (f'<p class="bad">Lỗi: {_e(q["loi"])}</p>' if q["loi"] else "")
            + f"<h2>Câu hỏi</h2><pre>{_e(q['noi_dung'] or '(đã xóa nội dung khi hết hạn lưu)')}"
            f"</pre><h2>Câu trả lời ({_e(ans.get('loai'))})</h2>"
            f"<pre>{_e(ans.get('markdown'))}</pre>"
            "<h2>Các bước</h2><table><thead><tr><th>#</th><th>Tool</th><th>Tham số</th>"
            f"<th>Kết quả</th><th>ms</th></tr></thead><tbody>{steps}</tbody></table>"
            "<h2>Phản hồi</h2>"
            + (
                "<table><thead><tr><th>#</th><th>Lúc</th><th>Đánh giá</th><th>Lý do</th>"
                "<th>Điều</th><th>Ghi chú</th><th>Trạng thái</th></tr></thead>"
                f"<tbody>{fbs}</tbody></table>"
                if fbs
                else '<p class="muted">Chưa có.</p>'
            )
            + f"<h2>Xóa</h2><p>Dùng khi người hỏi xin xóa. {_delete_form(qid)}</p>"
        )
        return _page(f"Câu hỏi #{qid}", body)

    @r.get("/tim")
    def find(ngay: str | None = None, chu: str | None = None, da_xoa: int | None = None):
        tu = den = None
        if ngay:
            try:
                d = date.fromisoformat(ngay)
            except ValueError:
                raise HTTPException(422, "ngày dạng YYYY-MM-DD") from None
            tu = datetime(d.year, d.month, d.day, tzinfo=VN)
            den = tu + timedelta(days=1)
        chu = (chu or "").strip() or None
        rows = users.search_queries(tu, den, chu, limit=100)
        items = "".join(
            f'<tr><td><a href="/quan-tri/cau-hoi/{q["id"]}">{q["id"]}</a></td>'
            f"<td>{_vn(q['tao_luc'])}</td><td>{_e(_cut(q['noi_dung'], 160))}</td>"
            f"<td>{_delete_form(q['id'])}</td></tr>"
            for q in rows
        )
        done = f'<p class="ok">Đã xóa câu hỏi #{da_xoa}.</p>' if da_xoa else ""
        body = (
            done
            + '<p class="muted">Người xin xóa ghi ngày giờ hỏi và vài chữ đầu của câu hỏi. Ngày '
            "tính theo giờ Việt Nam; tìm chữ không phân biệt hoa thường.</p>"
            '<form class="filters" method="get" action="/quan-tri/tim">'
            f'<label>Ngày<br><input type="date" name="ngay" value="{_e(ngay)}"></label>'
            f'<label>Có chữ<br><input name="chu" value="{_e(chu)}" size="40"></label>'
            "<button>Tìm</button></form>"
            + (
                "<table><thead><tr><th>#</th><th>Lúc</th><th>Câu hỏi</th><th></th></tr></thead>"
                f"<tbody>{items}</tbody></table>"
                if rows
                else '<p class="muted">Không có câu hỏi nào khớp.</p>'
            )
        )
        return _page("Tìm và xóa câu hỏi", body)

    @r.post("/phan-hoi/{fid}/trang-thai")
    async def set_status(fid: int, request: Request) -> RedirectResponse:
        form = await _form(request)
        try:
            users.set_trang_thai(fid, form.get("trang_thai", ""))
        except ValueError:
            raise HTTPException(422, "trạng thái không hợp lệ") from None
        except KeyError:
            raise HTTPException(404, "không có phản hồi này") from None
        return RedirectResponse(_safe_back(form.get("quay_lai")), status_code=303)

    @r.post("/cau-hoi/{qid}/xoa")
    def delete(qid: int) -> RedirectResponse:
        if not users.delete_query(qid):
            raise HTTPException(404, "không có câu hỏi này")
        return RedirectResponse(f"/quan-tri/tim?da_xoa={qid}", status_code=303)

    # Hai router riêng: dependency của trang cần đăng nhập không áp lên trang đăng nhập.
    parent = APIRouter(include_in_schema=False)
    parent.include_router(login)
    parent.include_router(r)
    return parent
