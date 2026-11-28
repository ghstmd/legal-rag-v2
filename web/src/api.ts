import type { DieuDetail, FinalAnswer, Health, TreeNode, VanBanDetail } from "./types";

async function getJson<T>(url: string): Promise<T> {
  const r = await fetch(url);
  if (!r.ok) throw new Error(`${r.status}: ${(await r.json().catch(() => ({}))).detail ?? r.statusText}`);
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
  feedback: (query_id: number, dung: boolean, ghi_chu?: string) =>
    fetch("/api/phan-hoi", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ query_id, dung, ghi_chu }),
    }),
};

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
  onError: (msg: string) => void;
}

/** POST /api/chat và đọc luồng SSE (EventSource không hỗ trợ POST nên tự đọc). */
export async function chat(
  question: string,
  history: { hoi: string; dap?: string }[],
  sessionId: string,
  h: ChatHandlers,
  signal?: AbortSignal,
): Promise<void> {
  const r = await fetch("/api/chat", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ cau_hoi: question, session_id: sessionId, lich_su: history }),
    signal,
  });
  if (!r.ok || !r.body) {
    const detail = (await r.json().catch(() => ({}))).detail ?? r.statusText;
    h.onError(`${r.status}: ${detail}`);
    return;
  }
  const reader = r.body.getReader();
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
