import { markStreamOff, streamOff } from "./storage";
import type { DieuDetail, FinalAnswer, Health, TreeNode, Usage, VanBanDetail } from "./types";

/** Lỗi có mã từ API (giới hạn lượt, Turnstile, chế độ công khai): `detail = {ma, thong_bao}`. */
interface CodedDetail {
  ma: string;
  thong_bao: string;
}

function coded(detail: unknown): CodedDetail | null {
  if (detail && typeof detail === "object" && "ma" in detail && "thong_bao" in detail)
    return detail as CodedDetail;
  return null;
}

async function errorText(r: Response): Promise<{ text: string; ma?: string }> {
  const detail = (await r.json().catch(() => ({}))).detail;
  const c = coded(detail);
  if (c) return { text: c.thong_bao, ma: c.ma };
  if (r.status === 422) return { text: "Dữ liệu gửi lên không hợp lệ." };
  return { text: `${r.status}: ${typeof detail === "string" ? detail : r.statusText}` };
}

async function getJson<T>(url: string): Promise<T> {
  const r = await fetch(url);
  if (!r.ok) throw new Error((await errorText(r)).text);
  return r.json() as Promise<T>;
}

export const api = {
  health: () => getJson<Health>("/health"),
  tree: (id: string) =>
    getJson<{ id: string; ten: string; breadcrumb: { id: string; ten: string }[]; con: TreeNode[] }>(
      `/api/cay/${encodeURIComponent(id)}`,
    ),
  dieu: (id: string) => getJson<DieuDetail>(`/api/dieu/${encodeURIComponent(id)}`),
  vanBan: (id: string) => getJson<VanBanDetail>(`/api/van-ban/${encodeURIComponent(id)}`),
  toanVan: (id: string) =>
    getJson<{ noi_dung_md: string; vi_tri_dieu: Record<string, number> }>(
      `/api/van-ban/${encodeURIComponent(id)}/toan-van`,
    ),
  evalReports: () => getJson<Record<string, EvalReport>>("/api/eval"),
  usage: (sessionId: string) => getJson<Usage>(`/api/luot?session_id=${encodeURIComponent(sessionId)}`),
  /** Gửi hoặc cập nhật phản hồi của phiên (mỗi câu hỏi một bản, mỗi điều một bản). */
  feedback: (b: FeedbackBody) => post("/api/phan-hoi", b),
  /** Xóa mọi câu hỏi của một hội thoại trên máy chủ. */
  deleteConversation: (session_id: string) => post("/api/hoi-thoai/xoa", { session_id }),
};

async function post(url: string, body: unknown): Promise<void> {
  const r = await fetch(url, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });
  if (!r.ok) throw new Error((await errorText(r)).text);
}

export interface FeedbackBody {
  query_id: number;
  session_id: string;
  dung: boolean;
  ly_do?: string[];
  ghi_chu?: string | null;
  dieu_id?: string | null;
}

export interface EvalReport {
  che_do: string;
  ngay: string;
  commit: string;
  model?: string;
  provider?: string;
  prompt?: string;
  so_cau: number;
  so_cau_da_duyet: number;
  canh_bao_loi_thoi_dung?: number | null;
  chi_so: { tong: Record<string, number>; theo_nhom: Record<string, Record<string, number>> };
}

export interface ChatHandlers {
  onStep: (tool: string, args: Record<string, unknown>) => void;
  onStepDone: (tool: string, tom_tat: string, ms: number) => void;
  onToken: (text: string) => void;
  onUi: (ev: { loai: string; doc_id: string; dieu?: string | null }) => void;
  onDone: (final: FinalAnswer) => void;
  /** `ma` có khi API từ chối câu hỏi có lý do (qua_nhanh, het_luot_ngay, turnstile…). */
  onError: (msg: string, ma?: string) => void;
}

/** Sau chừng này mili giây chưa có sự kiện SSE nào thì coi đường truyền đang đệm cả luồng. */
const FIRST_EVENT_MS = 10_000;

/** POST /api/chat và đọc luồng SSE (EventSource không hỗ trợ POST nên tự đọc).
 *
 *  Nếu đường truyền đệm SSE (câu trước không nhận được sự kiện đầu trong 10 giây), hỏi bằng
 *  `?stream=0`: chờ xong rồi nhận một JSON, gọi các handler theo đúng thứ tự như SSE. Câu đang hỏi
 *  thì vẫn chờ tiếp trên SSE (gửi lại sẽ tốn thêm lượt). */
export async function chat(
  question: string,
  history: { hoi: string; dap?: string }[],
  sessionId: string,
  h: ChatHandlers,
  turnstile?: string | null,
  signal?: AbortSignal,
): Promise<void> {
  const json = streamOff();
  const r = await fetch(json ? "/api/chat?stream=0" : "/api/chat", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ cau_hoi: question, session_id: sessionId, lich_su: history, turnstile }),
    signal,
  });
  if (!r.ok || !r.body) {
    const e = await errorText(r);
    h.onError(e.text, e.ma);
    return;
  }
  if (json) {
    const d = (await r.json()) as FinalAnswer & { buoc?: { tool: string; args?: Record<string, unknown>; tom_tat: string; ms: number }[] };
    for (const s of d.buoc ?? []) {
      h.onStep(s.tool, s.args ?? {});
      h.onStepDone(s.tool, s.tom_tat, s.ms);
    }
    for (const u of d.ui ?? []) h.onUi(u);
    h.onToken(d.markdown ?? "");
    h.onDone(d);
    return;
  }
  let gotEvent = false;
  const timer = setTimeout(() => {
    if (!gotEvent) markStreamOff();
  }, FIRST_EVENT_MS);
  try {
    await readSse(r.body, h, () => {
      gotEvent = true;
      clearTimeout(timer);
    });
  } finally {
    clearTimeout(timer);
  }
}

async function readSse(body: ReadableStream<Uint8Array>, h: ChatHandlers, onEvent: () => void): Promise<void> {
  const reader = body.getReader();
  const decoder = new TextDecoder();
  let buf = "";
  for (;;) {
    const { value, done } = await reader.read();
    if (done) break;
    buf += decoder.decode(value, { stream: true });
    let i;
    while ((i = buf.indexOf("\n\n")) >= 0) {
      const block = buf.slice(0, i);
      buf = buf.slice(i + 2);
      let event = "message";
      let data = "";
      for (const line of block.split("\n")) {
        if (line.startsWith("event: ")) event = line.slice(7);
        else if (line.startsWith("data: ")) data += line.slice(6);
      }
      if (!data) continue;
      onEvent();
      const d = JSON.parse(data);
      if (event === "buoc") h.onStep(d.tool, d.args ?? {});
      else if (event === "buoc_xong") h.onStepDone(d.tool, d.tom_tat, d.ms);
      else if (event === "token") h.onToken(d.text);
      else if (event === "ui") h.onUi(d);
      else if (event === "ket_thuc") h.onDone(d as FinalAnswer);
      else if (event === "loi") h.onError(d.thong_bao);
    }
  }
}
