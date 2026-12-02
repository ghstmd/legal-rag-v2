import { useCallback, useEffect, useRef, useState } from "react";
import { api, chat, type ChatHandlers } from "./api";
import AboutPage from "./components/AboutPage";
import AnswerCard from "./components/AnswerCard";
import EvalPage from "./components/EvalPage";
import PrivacyNotice from "./components/PrivacyNotice";
import PrivacyPage from "./components/PrivacyPage";
import SidePanel from "./components/SidePanel";
import TreeBrowser from "./components/TreeBrowser";
import Turnstile from "./components/Turnstile";
import UsageLine from "./components/UsageLine";
import {
  loadConversations,
  markPrivacySeen,
  newId,
  newSessionId,
  privacySeen,
  saveConversations,
  sessionId,
} from "./storage";
import type { Conversation, Health, Message, Panel, Usage } from "./types";

type Route = "chat" | "eval" | "gioi-thieu" | "quyen-rieng-tu";
const routeOf = (): Route => {
  const h = window.location.hash.replace("#", "");
  return h === "eval" || h === "gioi-thieu" || h === "quyen-rieng-tu" ? h : "chat";
};
// Câu bị từ chối vì giới hạn: hiện như thông báo, không phải lỗi hệ thống.
const LIMIT_CODES = new Set(["qua_nhanh", "het_luot_ngay", "het_luot_ngay_ip", "het_luot_phien", "turnstile"]);
/** Link sâu: #dieu/<id> hoặc #van-ban/<id>[/<số điều>] mở thẳng khung bên. */
const panelOf = (): Panel => {
  const h = decodeURIComponent(window.location.hash.replace("#", ""));
  if (h.startsWith("dieu/")) return { kind: "dieu", id: h.slice(5) };
  if (h.startsWith("van-ban/")) {
    const [id, dieu] = h.slice(8).split("/");
    return { kind: "van_ban", id, dieu: dieu ?? null };
  }
  return null;
};

const EXAMPLES = [
  "Người lao động bị sa thải trong những trường hợp nào?",
  "Lao động nữ được nghỉ thai sản bao lâu?",
  "Tài sản gồm những gì theo Bộ luật Dân sự?",
];

function newConversation(): Conversation {
  return { id: newId(), sessionId: newSessionId(), title: "Cuộc hỏi đáp mới", messages: [], updated: Date.now() };
}

/** Mã phiên của hội thoại; hội thoại tạo trước khi có mã riêng dùng mã của tab. */
const sessionOf = (c: Conversation): string => c.sessionId ?? sessionId();

/** Hội thoại đã có câu hỏi được máy chủ ghi lại (có query_id). */
const hasServerData = (c: Conversation): boolean => c.messages.some((m) => m.final?.query_id);

export default function App() {
  const [route, setRoute] = useState<Route>(routeOf());
  const [health, setHealth] = useState<Health | null>(null);
  const [convs, setConvs] = useState<Conversation[]>(() => {
    const list = loadConversations();
    return list.length ? list : [newConversation()];
  });
  const [activeId, setActiveId] = useState<string>(() => convs[0].id);
  const [panel, setPanel] = useState<Panel>(panelOf());
  const [input, setInput] = useState("");
  const [busy, setBusy] = useState(false);
  const [showSide, setShowSide] = useState(false);
  const [noticeClosed, setNoticeClosed] = useState(privacySeen());
  // Turnstile: cần token ở câu đầu của mỗi phiên (mỗi hội thoại); máy chủ nhớ phiên đã qua.
  const [tsToken, setTsToken] = useState<string | null>(null);
  const [tsPassed, setTsPassed] = useState<ReadonlySet<string>>(new Set());
  const [tsReset, setTsReset] = useState(0);
  const onTsToken = useCallback((t: string | null) => setTsToken(t), []);
  const endRef = useRef<HTMLDivElement>(null);
  const publicMode = !!health?.cong_khai;
  const siteKey = health?.turnstile_site_key ?? null;

  const active = convs.find((c) => c.id === activeId) ?? convs[0];
  const activeSession = sessionOf(active);
  const needToken = !!siteKey && !tsPassed.has(activeSession);
  const [usage, setUsage] = useState<Usage | null>(null);
  const refreshUsage = useCallback((sid: string) => {
    api.usage(sid).then(setUsage).catch(() => setUsage(null));
  }, []);
  useEffect(() => {
    refreshUsage(activeSession);
  }, [activeSession, refreshUsage]);

  useEffect(() => {
    const onHash = () => {
      setRoute(routeOf());
      const p = panelOf();
      if (p) setPanel(p);
    };
    window.addEventListener("hashchange", onHash);
    api.health().then(setHealth).catch(() => setHealth(null));
    return () => window.removeEventListener("hashchange", onHash);
  }, []);
  useEffect(() => {
    saveConversations(convs);
  }, [convs]);
  // Thân effect phải trả về undefined: Chrome mới trả Promise từ scrollIntoView, React sẽ coi đó
  // là hàm dọn dẹp và gọi nó.
  useEffect(() => {
    endRef.current?.scrollIntoView({ block: "end" });
  }, [active.messages]);

  const update = useCallback((convId: string, fn: (msgs: Message[]) => Message[]) => {
    setConvs((cs) =>
      cs.map((c) => (c.id === convId ? { ...c, messages: fn(c.messages), updated: Date.now() } : c)),
    );
  }, []);

  const ask = useCallback(
    async (q: string) => {
      const question = q.trim();
      if (!question || busy || (needToken && !tsToken)) return;
      setBusy(true);
      setInput("");
      const convId = active.id;
      const sid = activeSession;
      const history = [];
      const msgs = active.messages;
      for (let i = 0; i + 1 < msgs.length; i += 2) {
        if (msgs[i].role === "user" && msgs[i + 1]?.role === "assistant")
          history.push({ hoi: msgs[i].text, dap: msgs[i + 1].final?.markdown ?? msgs[i + 1].text });
      }
      const aid = newId();
      setConvs((cs) =>
        cs.map((c) =>
          c.id === convId
            ? {
                ...c,
                title: c.messages.length ? c.title : question.slice(0, 60),
                messages: [
                  ...c.messages,
                  { id: newId(), role: "user", text: question },
                  { id: aid, role: "assistant", text: "", steps: [], pending: true },
                ],
                updated: Date.now(),
              }
            : c,
        ),
      );
      const patch = (fn: (m: Message) => Message) =>
        update(convId, (ms) => ms.map((m) => (m.id === aid ? fn(m) : m)));
      try {
        const handlers: ChatHandlers = {
          onStep: (tool, args) => patch((m) => ({ ...m, steps: [...(m.steps ?? []), { tool, args }] })),
          onStepDone: (tool, tom_tat, ms) =>
            patch((m) => {
              const steps = [...(m.steps ?? [])];
              const last = steps.length - 1;
              if (last >= 0 && steps[last].tool === tool) steps[last] = { ...steps[last], tom_tat, ms, xong: true };
              return { ...m, steps };
            }),
          onToken: (t) => patch((m) => ({ ...m, text: m.text + t })),
          onUi: (ev) => {
            if (ev.loai === "mo_van_ban") setPanel({ kind: "van_ban", id: ev.doc_id, dieu: ev.dieu });
          },
          onDone: (final) => {
            setTsPassed((s) => new Set(s).add(sid));
            patch((m) => ({ ...m, final, pending: false }));
          },
          onError: (msg, ma) => {
            if (ma === "turnstile") {
              setTsPassed((s) => {
                const next = new Set(s);
                next.delete(sid);
                return next;
              });
              setTsReset((n) => n + 1);
            }
            patch((m) => (ma && LIMIT_CODES.has(ma) ? { ...m, notice: msg } : { ...m, error: msg }));
          },
        };
        await chat(question, history.slice(-3), sid, handlers, needToken ? tsToken : null);
      } catch (e) {
        patch((m) => ({ ...m, error: (e as Error).message, pending: false }));
      } finally {
        patch((m) => ({ ...m, pending: false }));
        setBusy(false);
        refreshUsage(sid);
      }
    },
    [active, activeSession, busy, update, needToken, tsToken, refreshUsage],
  );

  /** Xóa các hội thoại khỏi trình duyệt, và câu hỏi của chúng trên máy chủ. */
  const removeConversations = async (targets: Conversation[]) => {
    const n = targets.length;
    const legacy = targets.some((c) => !c.sessionId && hasServerData(c));
    const msg =
      (n === 1 ? `Xóa hội thoại "${targets[0].title}"?` : `Xóa toàn bộ ${n} hội thoại?`) +
      " Các câu hỏi đã gửi cũng bị xóa khỏi máy chủ." +
      (legacy
        ? " Hội thoại tạo trước khi có tính năng này chỉ xóa được trên trình duyệt; trên máy chủ chúng tự xóa sau 90 ngày."
        : "");
    if (!window.confirm(msg)) return;
    const sessions = [...new Set(targets.filter((c) => c.sessionId && hasServerData(c)).map((c) => c.sessionId!))];
    try {
      await Promise.all(sessions.map((s) => api.deleteConversation(s)));
    } catch (e) {
      window.alert(`Chưa xóa được trên máy chủ: ${(e as Error).message}`);
      return;
    }
    const gone = new Set(targets.map((c) => c.id));
    const left = convs.filter((c) => !gone.has(c.id));
    const next = left.length ? left : [newConversation()];
    setConvs(next);
    if (gone.has(active.id)) setActiveId(next[0].id);
    setPanel(null);
  };

  const asOf = health?.du_lieu_tinh_den ?? "21/7/2026";
  const openPanel = (p: Panel) => {
    setPanel(p);
    setShowSide(false);
  };

  return (
    <div className="app">
      <header className="topbar">
        <button className="menu" onClick={() => setShowSide(!showSide)} aria-label="Mở danh mục">
          ☰
        </button>
        <a className="brand" href="#">
          Tra cứu pháp điển
        </a>
        <span className="asof">Dữ liệu tính đến {asOf}, nguồn Bộ Tư pháp</span>
        <nav className="links">
          <a href="#" aria-current={route === "chat"}>
            Hỏi đáp
          </a>
          <a href="#eval" aria-current={route === "eval"}>
            Báo cáo eval
          </a>
          <a href="#gioi-thieu" aria-current={route === "gioi-thieu"}>
            Giới thiệu
          </a>
          {publicMode && (
            <a href="#quyen-rieng-tu" aria-current={route === "quyen-rieng-tu"}>
              Quyền riêng tư
            </a>
          )}
        </nav>
      </header>

      {publicMode && !noticeClosed && route !== "quyen-rieng-tu" && (
        <PrivacyNotice
          onClose={() => {
            markPrivacySeen();
            setNoticeClosed(true);
          }}
        />
      )}
      {route === "eval" && <EvalPage />}
      {route === "gioi-thieu" && <AboutPage asOf={asOf} publicMode={publicMode} />}
      {route === "quyen-rieng-tu" && <PrivacyPage />}
      {route === "chat" && (
        <div className={`columns ${panel ? "has-panel" : ""}`}>
          <aside className={`left ${showSide ? "open" : ""}`}>
            <button
              className="new-chat"
              onClick={() => {
                const c = newConversation();
                setConvs([c, ...convs]);
                setActiveId(c.id);
                setShowSide(false);
              }}
            >
              + Hỏi mới
            </button>
            <h2 className="side-title">Lịch sử</h2>
            <ul className="history">
              {convs
                .slice()
                .sort((a, b) => b.updated - a.updated)
                .map((c) => (
                  <li key={c.id} className="history-item">
                    <button
                      aria-current={c.id === active.id}
                      onClick={() => {
                        setActiveId(c.id);
                        setShowSide(false);
                      }}
                    >
                      {c.title}
                    </button>
                    {c.messages.length > 0 && (
                      <button
                        className="history-del"
                        aria-label={`Xóa hội thoại ${c.title}`}
                        title="Xóa hội thoại"
                        disabled={busy}
                        onClick={() => removeConversations([c])}
                      >
                        ✕
                      </button>
                    )}
                  </li>
                ))}
            </ul>
            {convs.some((c) => c.messages.length > 0) && (
              <button
                className="history-clear"
                disabled={busy}
                onClick={() => removeConversations(convs.filter((c) => c.messages.length > 0))}
              >
                Xóa toàn bộ lịch sử
              </button>
            )}
            <TreeBrowser onOpen={openPanel} />
          </aside>

          <main className="center">
            <div className="messages">
              {active.messages.length === 0 && (
                <div className="welcome">
                  <h1>Hỏi về pháp luật Việt Nam</h1>
                  <p className="muted">
                    Câu trả lời trích dẫn tới từng Điều của Bộ pháp điển. Bấm vào trích dẫn để xem nguyên văn.
                  </p>
                  <div className="choices">
                    {EXAMPLES.map((e) => (
                      <button key={e} onClick={() => ask(e)}>
                        {e}
                      </button>
                    ))}
                  </div>
                  {health && !health.llm_san_sang && (
                    <p className="error">Chưa cấu hình LLM: thêm GEMINI_API_KEY vào .env rồi khởi động lại.</p>
                  )}
                </div>
              )}
              {active.messages.map((m) =>
                m.role === "user" ? (
                  <p key={m.id} className="question">
                    {m.text}
                  </p>
                ) : (
                  <AnswerCard
                    key={m.id}
                    msg={m}
                    sessionId={activeSession}
                    onOpen={openPanel}
                    onChoose={(t) => setInput((v) => (v ? `${v} ${t}` : t))}
                    onFeedback={(feedback) =>
                      update(active.id, (ms) => ms.map((x) => (x.id === m.id ? { ...x, feedback } : x)))
                    }
                  />
                ),
              )}
              <div ref={endRef} />
            </div>
            <form
              className="composer"
              onSubmit={(e) => {
                e.preventDefault();
                ask(input);
              }}
            >
              <textarea
                value={input}
                maxLength={2000}
                placeholder="Nhập câu hỏi…"
                rows={2}
                onChange={(e) => setInput(e.target.value)}
                onKeyDown={(e) => {
                  if (e.key === "Enter" && !e.shiftKey) {
                    e.preventDefault();
                    ask(input);
                  }
                }}
              />
              <button type="submit" disabled={busy || !input.trim() || (needToken && !tsToken)}>
                {busy ? "Đang trả lời…" : "Gửi"}
              </button>
              {needToken && siteKey && <Turnstile siteKey={siteKey} onToken={onTsToken} resetKey={tsReset} />}
              <UsageLine u={usage} />
            </form>
          </main>

          <aside className={`right ${panel ? "open" : ""}`}>
            <SidePanel panel={panel} publicMode={publicMode} onOpen={openPanel} onClose={() => setPanel(null)} />
          </aside>
        </div>
      )}
    </div>
  );
}
