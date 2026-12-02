import { useEffect, useState } from "react";

type Kind = "loi" | "ok";
interface Item {
  id: number;
  text: string;
  kind: Kind;
}

const listeners = new Set<(t: Item) => void>();
let next = 0;

/** Thông báo ngắn ở góc màn hình, tự ẩn sau 5 giây. Gọi được từ bất kỳ đâu. */
export function toast(text: string, kind: Kind = "loi"): void {
  const item = { id: ++next, text, kind };
  listeners.forEach((l) => l(item));
}

export default function Toaster() {
  const [items, setItems] = useState<Item[]>([]);
  useEffect(() => {
    const add = (t: Item) => {
      setItems((xs) => [...xs, t]);
      window.setTimeout(() => setItems((xs) => xs.filter((x) => x.id !== t.id)), 5000);
    };
    listeners.add(add);
    return () => {
      listeners.delete(add);
    };
  }, []);
  return (
    <div className="toasts" role="status" aria-live="polite">
      {items.map((t) => (
        <div key={t.id} className={`toast toast-${t.kind}`}>
          <span>{t.text}</span>
          <button aria-label="Đóng" onClick={() => setItems((xs) => xs.filter((x) => x.id !== t.id))}>
            ✕
          </button>
        </div>
      ))}
    </div>
  );
}
