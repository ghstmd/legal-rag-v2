import type { Conversation } from "./types";

// Lịch sử hội thoại lưu trong trình duyệt (chỉ người xem này thấy). Mọi truy cập đều bọc
// try/catch: chế độ ẩn danh hoặc bị chặn lưu trữ thì vẫn chạy, chỉ không nhớ lịch sử.
const KEY = "legal-rag:conversations:v1";
const SESSION = "legal-rag:session";

export function loadConversations(): Conversation[] {
  try {
    const raw = localStorage.getItem(KEY);
    return raw ? (JSON.parse(raw) as Conversation[]) : [];
  } catch {
    return [];
  }
}

export function saveConversations(list: Conversation[]): void {
  try {
    localStorage.setItem(KEY, JSON.stringify(list.slice(0, 50)));
  } catch {
    /* bỏ qua */
  }
}

export function sessionId(): string {
  try {
    let s = sessionStorage.getItem(SESSION);
    if (!s) {
      s = crypto.randomUUID();
      sessionStorage.setItem(SESSION, s);
    }
    return s;
  } catch {
    return "anon";
  }
}

const PRIVACY = "legal-rag:privacy:v1";

/** Đã đọc hộp thông báo quyền riêng tư chưa. Không đọc được bộ nhớ thì coi như chưa. */
export function privacySeen(): boolean {
  try {
    return localStorage.getItem(PRIVACY) === "1";
  } catch {
    return false;
  }
}

export function markPrivacySeen(): void {
  try {
    localStorage.setItem(PRIVACY, "1");
  } catch {
    /* bỏ qua */
  }
}

/** UUID cho mã phiên của một hội thoại. */
export function newSessionId(): string {
  try {
    return crypto.randomUUID();
  } catch {
    const h = Array.from({ length: 32 }, () => Math.floor(Math.random() * 16).toString(16)).join("");
    return `${h.slice(0, 8)}-${h.slice(8, 12)}-4${h.slice(13, 16)}-a${h.slice(17, 20)}-${h.slice(20)}`;
  }
}

export function newId(): string {
  return Math.random().toString(36).slice(2, 10) + Date.now().toString(36);
}

// Đường truyền đệm cả luồng SSE (không nhận được sự kiện đầu trong 10 giây): các câu sau trong tab
// này hỏi bằng chế độ JSON một lần (/api/chat?stream=0).
const STREAM_OFF = "legal-rag:stream-off";

export function streamOff(): boolean {
  try {
    return sessionStorage.getItem(STREAM_OFF) === "1";
  } catch {
    return false;
  }
}

export function markStreamOff(): void {
  try {
    sessionStorage.setItem(STREAM_OFF, "1");
  } catch {
    /* bỏ qua */
  }
}
