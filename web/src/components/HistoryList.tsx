import { useMemo, useState } from "react";
import type { Conversation } from "../types";

/** Bỏ dấu, chữ thường: tìm "hop dong" ra "Hợp đồng". */
function fold(s: string): string {
  return s
    .normalize("NFD")
    .replace(/[̀-ͯ]/g, "")
    .replace(/đ/g, "d")
    .replace(/Đ/g, "D")
    .toLowerCase();
}

const DAY = 24 * 3600 * 1000;

function groupOf(ts: number, now: number): string {
  const start = new Date(now);
  start.setHours(0, 0, 0, 0);
  const today = start.getTime();
  if (ts >= today) return "Hôm nay";
  if (ts >= today - DAY) return "Hôm qua";
  if (ts >= today - 7 * DAY) return "7 ngày qua";
  return "Cũ hơn";
}

export default function HistoryList({
  convs,
  activeId,
  busy,
  onSelect,
  onRename,
  onDelete,
}: {
  convs: Conversation[];
  activeId: string;
  busy: boolean;
  onSelect: (id: string) => void;
  onRename: (id: string, title: string) => void;
  onDelete: (targets: Conversation[]) => void;
}) {
  const [query, setQuery] = useState("");
  const [editing, setEditing] = useState<string | null>(null);
  const [draft, setDraft] = useState("");

  const groups = useMemo(() => {
    const q = fold(query.trim());
    const now = Date.now();
    const out = new Map<string, Conversation[]>();
    convs
      .filter((c) => c.messages.length > 0 || c.id === activeId)
      .filter((c) => !q || fold(c.title).includes(q) || c.messages.some((m) => m.role === "user" && fold(m.text).includes(q)))
      .sort((a, b) => b.updated - a.updated)
      .forEach((c) => {
        const g = groupOf(c.updated, now);
        out.set(g, [...(out.get(g) ?? []), c]);
      });
    return [...out.entries()];
  }, [convs, query, activeId]);

  const startEdit = (c: Conversation) => {
    setEditing(c.id);
    setDraft(c.title);
  };
  const finishEdit = (save: boolean) => {
    if (save && editing && draft.trim()) onRename(editing, draft.trim().slice(0, 80));
    setEditing(null);
  };
  const withMessages = convs.filter((c) => c.messages.length > 0);

  return (
    <div className="history-box">
      {withMessages.length > 3 && (
        <input
          className="history-search"
          type="search"
          value={query}
          placeholder="Tìm trong lịch sử…"
          aria-label="Tìm trong lịch sử"
          onChange={(e) => setQuery(e.target.value)}
        />
      )}
      {groups.length === 0 && <p className="muted small">{query ? "Không có hội thoại nào khớp." : "Chưa có hội thoại."}</p>}
      {groups.map(([label, items]) => (
        <div key={label}>
          <h3 className="history-group">{label}</h3>
          <ul className="history">
            {items.map((c) => (
              <li key={c.id} className="history-item">
                {editing === c.id ? (
                  <input
                    className="history-rename"
                    value={draft}
                    autoFocus
                    aria-label="Tên hội thoại"
                    onChange={(e) => setDraft(e.target.value)}
                    onBlur={() => finishEdit(true)}
                    onKeyDown={(e) => {
                      if (e.key === "Enter") finishEdit(true);
                      if (e.key === "Escape") finishEdit(false);
                    }}
                  />
                ) : (
                  <button
                    aria-current={c.id === activeId}
                    onClick={() => onSelect(c.id)}
                    onDoubleClick={() => c.messages.length && startEdit(c)}
                    title={c.title}
                  >
                    {c.title}
                  </button>
                )}
                {c.messages.length > 0 && editing !== c.id && (
                  <span className="history-actions">
                    <button
                      className="history-act"
                      aria-label={`Đổi tên hội thoại ${c.title}`}
                      title="Đổi tên"
                      onClick={() => startEdit(c)}
                    >
                      ✎
                    </button>
                    <button
                      className="history-act history-del"
                      aria-label={`Xóa hội thoại ${c.title}`}
                      title="Xóa hội thoại"
                      disabled={busy}
                      onClick={() => onDelete([c])}
                    >
                      ✕
                    </button>
                  </span>
                )}
              </li>
            ))}
          </ul>
        </div>
      ))}
      {withMessages.length > 0 && (
        <button className="history-clear" disabled={busy} onClick={() => onDelete(withMessages)}>
          Xóa toàn bộ lịch sử
        </button>
      )}
    </div>
  );
}
