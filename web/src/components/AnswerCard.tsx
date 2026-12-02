import { useEffect, useRef, useState } from "react";
import ReactMarkdown, { type Components } from "react-markdown";
import remarkGfm from "remark-gfm";
import { api } from "../api";
import type { Citation, DieuDetail, FeedbackState, Message, Panel } from "../types";
import FeedbackBar from "./FeedbackBar";
import { toast } from "./Toaster";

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

// Bảng (câu trả lời so sánh nhiều mục) nằm trong khung cuộn ngang được trên điện thoại.
const MD_COMPONENTS: Components = {
  table: ({ node: _node, ...props }) => (
    <div className="table-wrap">
      <table {...props} />
    </div>
  ),
};

/** Bỏ phần "Căn cứ" và "Nguồn web" trong markdown: giao diện hiện bằng chip. */
function body(md: string): string {
  return md.split("\n\n**Căn cứ:**")[0].split("\n\n**Nguồn web, chưa kiểm chứng:**")[0];
}

// Nội dung điều đã tải để xem trước, dùng chung giữa các chip.
const previews = new Map<string, Promise<DieuDetail>>();
function loadPreview(id: string): Promise<DieuDetail> {
  let p = previews.get(id);
  if (!p) {
    p = api.dieu(id);
    p.catch(() => previews.delete(id));
    previews.set(id, p);
  }
  return p;
}

/** Xem trước điều được trích khi rê chuột hoặc focus vào chip (không mở khung bên). */
function Preview({ id }: { id: string }) {
  const [d, setD] = useState<DieuDetail | null>(null);
  useEffect(() => {
    let alive = true;
    loadPreview(id)
      .then((x) => alive && setD(x))
      .catch(() => undefined);
    return () => {
      alive = false;
    };
  }, [id]);
  const text = d?.noi_dung.replace(/\s+/g, " ") ?? "";
  return (
    <span className="chip-preview" role="tooltip">
      {d ? (
        <>
          <b>{d.ten}</b>
          <span className="muted small">{d.breadcrumb.map((b) => b.ten).join(" › ")}</span>
          <span>{text.length > 320 ? `${text.slice(0, 320)}…` : text}</span>
          <span className="muted small">Bấm để xem đầy đủ</span>
        </>
      ) : (
        <span className="muted">Đang tải…</span>
      )}
    </span>
  );
}

function Chip({
  c,
  n,
  queryId,
  sessionId,
  onOpen,
}: {
  c: Citation;
  n: number;
  queryId: number;
  sessionId: string;
  onOpen: (p: Panel) => void;
}) {
  const stale = c.loi_thoi?.co_the_loi_thoi;
  const [show, setShow] = useState(false);
  const timer = useRef<number | undefined>(undefined);
  const hover = matchMedia("(hover: hover)").matches;
  const enter = () => {
    if (c.loai !== "dieu" || !hover) return;
    window.clearTimeout(timer.current);
    timer.current = window.setTimeout(() => setShow(true), 250);
  };
  const leave = () => {
    window.clearTimeout(timer.current);
    setShow(false);
  };
  useEffect(() => () => window.clearTimeout(timer.current), []);
  return (
    <span className="chip-wrap" onMouseEnter={enter} onMouseLeave={leave}>
      <button
        className={`chip ${stale ? "chip-stale" : ""} ${c.loai === "van_ban" ? "chip-doc" : ""}`}
        onFocus={enter}
        onBlur={leave}
        onClick={() => {
          leave();
          onOpen(
            c.loai === "dieu"
              ? { kind: "dieu", id: c.id, cauHoi: queryId, phien: sessionId }
              : { kind: "van_ban", id: c.id },
          );
        }}
        aria-label={`Căn cứ ${n}: ${c.ten}`}
      >
        <span className="chip-n">{n}</span>
        <span className="chip-t">{c.ten}</span>
        {c.loai === "van_ban" && <span className="chip-tag">văn bản gốc</span>}
        {stale && <span className="chip-tag">có thể đã thay đổi</span>}
      </button>
      {show && <Preview id={c.id} />}
    </span>
  );
}

function Skeleton() {
  return (
    <div className="skeleton" aria-hidden>
      <span />
      <span />
      <span />
    </div>
  );
}

export default function AnswerCard({
  msg,
  sessionId,
  onOpen,
  onChoose,
  onFeedback,
}: {
  msg: Message;
  sessionId: string;
  onOpen: (p: Panel) => void;
  onChoose: (text: string) => void;
  onFeedback: (v: FeedbackState) => void;
}) {
  // Lịch sử cũ có thể lưu `feedback: true/false`: coi như chưa có phản hồi chi tiết.
  const fb = typeof msg.feedback === "object" ? msg.feedback : undefined;
  const f = msg.final;
  const steps = msg.steps ?? [];
  const running = steps.length && !steps[steps.length - 1].xong ? steps[steps.length - 1] : null;
  const text = f?.markdown || msg.text;

  const copy = async () => {
    if (!f) return;
    try {
      await navigator.clipboard.writeText(`${f.markdown}\n\nNội dung do AI tạo, không phải tư vấn pháp lý.`);
      toast("Đã chép câu trả lời.", "ok");
    } catch {
      toast("Trình duyệt không cho chép tự động.");
    }
  };

  return (
    <article className="answer" aria-busy={msg.pending}>
      {msg.pending && (
        <p className="status">
          <span className="spinner" aria-hidden />
          {running ? `Đang tra cứu: ${TOOL_LABEL[running.tool] ?? running.tool}…` : "Đang suy nghĩ…"}
          {steps.length > 0 && <span className="muted small"> · bước {steps.length}</span>}
        </p>
      )}
      {msg.pending && !text && <Skeleton />}
      {msg.error && <p className="error">Lỗi: {msg.error}</p>}
      {msg.notice && <p className="notice">{msg.notice}</p>}
      {text && (
        <div className="md">
          <ReactMarkdown remarkPlugins={[remarkGfm]} components={MD_COMPONENTS}>
            {body(text)}
          </ReactMarkdown>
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
        <section className="sources" aria-label="Căn cứ">
          <h3 className="section-label">Căn cứ</h3>
          <div className="chips">
            {f.trich_dan.map((c, i) => (
              <Chip key={c.id} c={c} n={i + 1} queryId={f.query_id} sessionId={sessionId} onOpen={onOpen} />
            ))}
          </div>
        </section>
      )}
      {f && f.nguon_web.length > 0 && (
        <section className="web">
          <h3 className="section-label web-label">Nguồn web, chưa kiểm chứng</h3>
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
        </section>
      )}
      {!msg.pending && steps.length > 0 && (
        <details className="steps">
          <summary>
            Cách tra cứu: {steps.length} bước
            {f && ` · ${f.thong_ke.llm_calls} lượt gọi mô hình · ${(f.thong_ke.ms / 1000).toFixed(1).replace(".", ",")} s`}
          </summary>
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
      {f && (
        <footer className="answer-foot">
          <span className="muted">Nội dung do AI tạo, không phải tư vấn pháp lý.</span>
          <button className="ghost" onClick={copy} title="Chép câu trả lời kèm danh sách căn cứ">
            Sao chép
          </button>
          <FeedbackBar queryId={f.query_id} sessionId={sessionId} value={fb} onSaved={onFeedback} />
        </footer>
      )}
    </article>
  );
}
