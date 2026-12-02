import { useState } from "react";
import { api } from "../api";
import type { FeedbackState } from "../types";

export const LY_DO: { ma: string; nhan: string }[] = [
  { ma: "trich_dan_sai", nhan: "Trích dẫn sai" },
  { ma: "thieu_can_cu", nhan: "Thiếu căn cứ" },
  { ma: "sai_noi_dung", nhan: "Sai nội dung" },
  { ma: "loi_thoi", nhan: "Luật đã thay đổi" },
  { ma: "khong_hieu_cau_hoi", nhan: "Không hiểu câu hỏi" },
  { ma: "khac", nhan: "Khác" },
];

/** 👍/👎 dưới câu trả lời. 👎 mở form lý do và ghi chú; gửi lại thì máy chủ cập nhật bản cũ. */
export default function FeedbackBar({
  queryId,
  sessionId,
  value,
  onSaved,
}: {
  queryId: number;
  sessionId: string;
  value?: FeedbackState;
  onSaved: (v: FeedbackState) => void;
}) {
  const [open, setOpen] = useState(false);
  const [reasons, setReasons] = useState<string[]>(value?.ly_do ?? []);
  const [note, setNote] = useState(value?.ghi_chu ?? "");
  const [sending, setSending] = useState(false);
  const [err, setErr] = useState<string | null>(null);

  const submit = async (v: FeedbackState) => {
    setSending(true);
    setErr(null);
    try {
      await api.feedback({
        query_id: queryId,
        session_id: sessionId,
        dung: v.dung,
        ly_do: v.ly_do,
        ghi_chu: v.ghi_chu || null,
      });
      onSaved(v);
      setOpen(false);
    } catch (e) {
      setErr((e as Error).message);
    } finally {
      setSending(false);
    }
  };
  const toggle = (ma: string) => setReasons((r) => (r.includes(ma) ? r.filter((x) => x !== ma) : [...r, ma]));

  return (
    <div className="fb-wrap">
      <span className="fb" role="group" aria-label="Đánh giá câu trả lời">
        <button
          aria-pressed={value?.dung === true}
          disabled={sending}
          title="Câu trả lời đúng"
          onClick={() => submit({ dung: true, ly_do: [] })}
        >
          👍
        </button>
        <button
          aria-pressed={value?.dung === false}
          aria-expanded={open}
          disabled={sending}
          title="Câu trả lời có chỗ sai"
          onClick={() => setOpen(!open)}
        >
          👎
        </button>
      </span>
      {value && !open && <span className="muted small fb-done">Đã ghi nhận, cảm ơn bạn. Bấm lại để sửa.</span>}
      {err && <span className="error small">{err}</span>}
      {open && (
        <form
          className="fb-form"
          onSubmit={(e) => {
            e.preventDefault();
            submit({ dung: false, ly_do: reasons, ghi_chu: note.trim() || undefined });
          }}
        >
          <p className="small">Sai ở đâu? Chọn một hoặc nhiều lý do.</p>
          <div className="fb-chips">
            {LY_DO.map((r) => (
              <button
                key={r.ma}
                type="button"
                className="fb-chip"
                aria-pressed={reasons.includes(r.ma)}
                onClick={() => toggle(r.ma)}
              >
                {r.nhan}
              </button>
            ))}
          </div>
          <textarea
            value={note}
            maxLength={2000}
            rows={3}
            placeholder="Ghi chú thêm (không bắt buộc). Đừng ghi họ tên, số giấy tờ, địa chỉ hay số điện thoại."
            onChange={(e) => setNote(e.target.value)}
          />
          <div className="fb-actions">
            <span className="muted small">{note.length}/2000</span>
            <button type="button" onClick={() => setOpen(false)}>
              Hủy
            </button>
            <button type="submit" className="primary" disabled={sending}>
              {sending ? "Đang gửi…" : "Gửi phản hồi"}
            </button>
          </div>
        </form>
      )}
    </div>
  );
}
