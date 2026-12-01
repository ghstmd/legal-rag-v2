import { useState } from "react";
import ReactMarkdown from "react-markdown";
import { api } from "../api";
import type { Citation, Message, Panel } from "../types";

const TOOL_LABEL: Record<string, string> = {
  tim_kiem: "tìm điều",
  duyet_cay: "duyệt cây",
  doc_dieu: "đọc điều",
  lien_quan: "xem liên quan",
  van_ban: "tra văn bản",
  mo_van_ban_goc: "mở văn bản gốc",
  doc_van_ban: "đọc văn bản gốc",
  tra_cuu_web: "tìm trên web",
  hoi_lai: "hỏi lại",
  tinh_ngay: "tính ngày",
  chuyen_gia: "hỏi chuyên gia",
};

/** Bỏ phần "Căn cứ" và "Nguồn web" trong markdown: giao diện hiện bằng chip. */
function body(md: string): string {
  return md.split("\n\n**Căn cứ:**")[0].split("\n\n**Nguồn web, chưa kiểm chứng:**")[0];
}

function Chip({ c, n, onOpen }: { c: Citation; n: number; onOpen: (p: Panel) => void }) {
  const stale = c.loi_thoi?.co_the_loi_thoi;
  return (
    <button
      className={`chip ${stale ? "chip-stale" : ""} ${c.loai === "van_ban" ? "chip-doc" : ""}`}
      onClick={() => onOpen(c.loai === "dieu" ? { kind: "dieu", id: c.id } : { kind: "van_ban", id: c.id })}
      title={c.duong_dan ?? c.ten}
    >
      <span className="chip-n">{n}</span>
      <span className="chip-t">{c.ten}</span>
      {c.loai === "van_ban" && <span className="chip-tag">văn bản gốc</span>}
      {stale && <span className="chip-tag">có thể đã thay đổi</span>}
    </button>
  );
}

export default function AnswerCard({
  msg,
  onOpen,
  onChoose,
}: {
  msg: Message;
  onOpen: (p: Panel) => void;
  onChoose: (text: string) => void;
}) {
  const [fb, setFb] = useState<boolean | undefined>(msg.feedback);
  const f = msg.final;
  const steps = msg.steps ?? [];
  const running = steps.length && !steps[steps.length - 1].xong ? steps[steps.length - 1] : null;

  return (
    <article className="answer" aria-busy={msg.pending}>
      {msg.pending && (
        <p className="status">
          <span className="spinner" aria-hidden />
          {running ? `Đang tra cứu: ${TOOL_LABEL[running.tool] ?? running.tool}…` : "Đang suy nghĩ…"}
        </p>
      )}
      {steps.length > 0 && (
        <details className="steps">
          <summary>{steps.length} bước tra cứu</summary>
          <ol>
            {steps.map((s, i) => (
              <li key={i}>
                <b>{TOOL_LABEL[s.tool] ?? s.tool}</b> <code>{JSON.stringify(s.args)}</code>
                {s.tom_tat && <span className="muted"> → {s.tom_tat}</span>}
              </li>
            ))}
          </ol>
        </details>
      )}
      {msg.error && <p className="error">Lỗi: {msg.error}</p>}
      {msg.notice && <p className="notice">{msg.notice}</p>}
      {(f?.markdown || msg.text) && (
        <div className="md">
          <ReactMarkdown>{body(f?.markdown ?? msg.text)}</ReactMarkdown>
        </div>
      )}
      {f?.loai === "hoi_lai" && f.lua_chon.length > 0 && (
        <div className="choices">
          {f.lua_chon.map((c) => (
            <button key={c} onClick={() => onChoose(c)}>
              {c}
            </button>
          ))}
        </div>
      )}
      {f && f.trich_dan.length > 0 && (
        <div className="chips" aria-label="Căn cứ">
          {f.trich_dan.map((c, i) => (
            <Chip key={c.id} c={c} n={i + 1} onOpen={onOpen} />
          ))}
        </div>
      )}
      {f && f.nguon_web.length > 0 && (
        <div className="web">
          <p className="web-label">Nguồn web, chưa kiểm chứng</p>
          <ul>
            {f.nguon_web.map((w) => (
              <li key={w.url}>
                <a href={w.url} target="_blank" rel="noreferrer">
                  {w.tieu_de || w.url}
                </a>
                {w.ngay && <span className="muted"> · {w.ngay}</span>}
              </li>
            ))}
          </ul>
        </div>
      )}
      {f && (
        <footer className="answer-foot">
          <span className="muted">Nội dung do AI tạo, không phải tư vấn pháp lý.</span>
          <span className="muted small">
            {f.thong_ke.buoc} bước · {f.thong_ke.llm_calls} lượt LLM · {(f.thong_ke.ms / 1000).toFixed(1)} s
          </span>
          <span className="fb">
            <button
              aria-pressed={fb === true}
              onClick={() => {
                setFb(true);
                api.feedback(f.query_id, true);
              }}
            >
              Đúng
            </button>
            <button
              aria-pressed={fb === false}
              onClick={() => {
                const note = window.prompt("Sai ở đâu? (không bắt buộc)") ?? undefined;
                setFb(false);
                api.feedback(f.query_id, false, note);
              }}
            >
              Sai
            </button>
          </span>
        </footer>
      )}
    </article>
  );
}
