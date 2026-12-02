import { useEffect, useMemo, useRef, useState } from "react";
import { api } from "../api";
import type { DieuDetail, Panel, VanBanDetail } from "../types";

function StaleNote({ muc, ly_do }: { muc: string | null; ly_do: { so_hieu?: string; tinh_trang?: string }[] }) {
  const newer = ly_do.map((r) => r.so_hieu ?? r.tinh_trang).filter(Boolean);
  return (
    <p className="stale-note">
      ⚠ Nội dung có thể đã thay đổi{muc === "manh" ? "" : " một phần"}
      {newer.length ? `: xem ${[...new Set(newer)].join(", ")}` : ""}.
    </p>
  );
}

const EDGE_LABEL: Record<string, string> = {
  SUA_DOI: "sửa đổi",
  THAY_THE: "thay thế",
  BAI_BO: "bãi bỏ",
  HUONG_DAN: "hướng dẫn",
};

const HEADING = /^(Điều\s+\d+[a-zđ]?\s*[.:]|Chương\s|CHƯƠNG\s|Mục\s|MỤC\s)/;
const BLOCK_START = /^(Điều\s+\d|Chương\s|CHƯƠNG\s|Mục\s|MỤC\s|Phần\s|PHẦN\s|\d+\.\s|[a-zđ]\)\s|[-–+•]\s)/;

/** Toàn văn vbpl hay bị ngắt dòng cứng giữa câu: gộp lại thành đoạn, tách ở đầu điều, chương,
 *  khoản, điểm, hoặc sau dấu kết câu. */
function reflow(text: string): string[] {
  const src = text.replace(/(^|\n)\s*Điều\s*\n\s*(\d)/g, "$1Điều $2").split("\n");
  const out: string[] = [];
  for (const raw of src) {
    const line = raw.trim();
    if (!line) continue;
    const prev = out[out.length - 1];
    const prevIsHeading = prev !== undefined && HEADING.test(prev);
    const continues =
      prev !== undefined &&
      !BLOCK_START.test(line) &&
      !/[.:;!?]$/.test(prev) &&
      (!prevIsHeading || /^[a-zà-ỹđ]/.test(line)); // tên điều bị ngắt dòng thì dòng sau viết thường
    if (continues) out[out.length - 1] = `${prev} ${line}`;
    else out.push(line);
  }
  return out;
}

/** Nút "Trích dẫn này không đúng" khi điều được mở từ trích dẫn của một câu trả lời. */
function ReportCitation({ queryId, phien, dieuId }: { queryId: number; phien: string; dieuId: string }) {
  const [state, setState] = useState<"idle" | "sending" | "done">("idle");
  const [err, setErr] = useState<string | null>(null);
  useEffect(() => {
    setState("idle");
    setErr(null);
  }, [queryId, dieuId]);
  if (state === "done") return <p className="muted small">Đã ghi nhận trích dẫn này không đúng. Cảm ơn bạn.</p>;
  return (
    <p className="report">
      <button
        disabled={state === "sending"}
        onClick={async () => {
          setState("sending");
          setErr(null);
          try {
            await api.feedback({
              query_id: queryId,
              session_id: phien,
              dung: false,
              ly_do: ["trich_dan_sai"],
              dieu_id: dieuId,
            });
            setState("done");
          } catch (e) {
            setErr((e as Error).message);
            setState("idle");
          }
        }}
      >
        Trích dẫn này không đúng
      </button>
      {err && <span className="error small"> {err}</span>}
    </p>
  );
}

function DieuView({
  id,
  cauHoi,
  phien,
  onOpen,
}: {
  id: string;
  cauHoi?: number;
  phien?: string;
  onOpen: (p: Panel) => void;
}) {
  const [d, setD] = useState<DieuDetail | null>(null);
  const [err, setErr] = useState<string | null>(null);
  useEffect(() => {
    setD(null);
    api.dieu(id).then(setD).catch((e: Error) => setErr(e.message));
  }, [id]);
  if (err) return <p className="error">{err}</p>;
  if (!d) return <p className="muted">Đang tải…</p>;
  const goc = d.van_ban_nguon.find((v) => v.vai_tro === "goc");
  return (
    <div>
      <p className="crumbs">{d.breadcrumb.map((b) => b.ten).join(" › ")}</p>
      <h2>{d.ten}</h2>
      {d.loi_thoi?.co_the_loi_thoi && <StaleNote muc={d.loi_thoi.muc} ly_do={d.loi_thoi.ly_do} />}
      <div className="dieu-body">
        {d.noi_dung.split("\n").map((line, i) => (
          <p key={i}>{line}</p>
        ))}
      </div>
      {d.ghi_chu_nguon && <p className="source-note">{d.ghi_chu_nguon}</p>}
      {cauHoi !== undefined && phien && <ReportCitation queryId={cauHoi} phien={phien} dieuId={d.id} />}
      <div className="panel-actions">
        {goc && (
          <button onClick={() => onOpen({ kind: "van_ban", id: goc.id, dieu: goc.dieu })}>
            Mở văn bản gốc ({goc.loai} {goc.so_hieu})
          </button>
        )}
        {d.url_phap_dien && (
          <a href={d.url_phap_dien} target="_blank" rel="noreferrer">
            Xem trên trang pháp điển
          </a>
        )}
      </div>
      {d.van_ban_nguon.filter((v) => v.vai_tro !== "goc").length > 0 && (
        <>
          <h3>Văn bản sửa đổi, bổ sung</h3>
          <ul>
            {d.van_ban_nguon
              .filter((v) => v.vai_tro !== "goc")
              .map((v) => (
                <li key={v.id}>
                  <button className="link" onClick={() => onOpen({ kind: "van_ban", id: v.id, dieu: v.dieu })}>
                    {v.loai} {v.so_hieu}
                  </button>
                </li>
              ))}
          </ul>
        </>
      )}
      {d.lien_quan.length > 0 && (
        <>
          <h3>Điều liên quan</h3>
          <ul>
            {d.lien_quan.map((r) => (
              <li key={r.id}>
                <button
                  className="link"
                  onClick={() => onOpen(r.id.startsWith("dieu:") ? { kind: "dieu", id: r.id } : { kind: "van_ban", id: r.id, dieu: r.dieu })}
                >
                  {r.ten}
                  {r.dieu ? ` (Điều ${r.dieu})` : ""}
                </button>
              </li>
            ))}
          </ul>
        </>
      )}
    </div>
  );
}

function VanBanView({
  id,
  dieu,
  publicMode,
  onOpen,
}: {
  id: string;
  dieu?: string | null;
  publicMode: boolean;
  onOpen: (p: Panel) => void;
}) {
  const [d, setD] = useState<VanBanDetail | null>(null);
  const [text, setText] = useState<string | null>(null);
  const [err, setErr] = useState<string | null>(null);
  const box = useRef<HTMLDivElement>(null);
  useEffect(() => {
    setD(null);
    setText(null);
    api.vanBan(id).then(setD).catch((e: Error) => setErr(e.message));
    // Bản công khai không hiển thị toàn văn (bản quyền thuvienphapluat.vn): chỉ metadata và liên kết.
    if (!publicMode) api.toanVan(id).then((r) => setText(r.noi_dung_md)).catch(() => setText(""));
  }, [id, publicMode]);
  const lines = useMemo(() => reflow(text ?? ""), [text]);
  useEffect(() => {
    if (!dieu || !box.current) return;
    const el = box.current.querySelector<HTMLElement>(`[data-dieu="${CSS.escape(String(dieu))}"]`);
    const container = box.current.closest<HTMLElement>(".right");
    if (!el || !container) return;
    // Tính vị trí theo khung cuộn (cột phải hoặc tấm trượt trên điện thoại), sau khi layout xong.
    const id = requestAnimationFrame(() => {
      const top = el.getBoundingClientRect().top - container.getBoundingClientRect().top + container.scrollTop - 8;
      container.scrollTo({ top });
    });
    return () => cancelAnimationFrame(id);
  }, [dieu, lines, d]);
  if (err) return <p className="error">{err}</p>;
  if (!d) return <p className="muted">Đang tải…</p>;
  return (
    <div>
      <p className="crumbs">
        Văn bản gốc · nguồn thuvienphapluat.vn{d.tinh_trang ? ` · ${d.tinh_trang}` : ""}
      </p>
      <h2>
        {d.loai} {d.so_hieu}
      </h2>
      <p className="doc-title">{d.title}</p>
      {d.bi_tac_dong_boi.length > 0 && (
        <p className="stale-note">
          Bị tác động bởi:{" "}
          {d.bi_tac_dong_boi.map((x, i) => (
            <span key={x.id}>
              {i > 0 && ", "}
              <button className="link" onClick={() => onOpen({ kind: "van_ban", id: x.id })}>
                {x.loai} {x.so_hieu}
              </button>{" "}
              ({EDGE_LABEL[x.loai_canh] ?? x.loai_canh.toLowerCase()})
            </span>
          ))}
        </p>
      )}
      <div className="panel-actions">
        {d.url && (
          <a href={d.url} target="_blank" rel="noreferrer">
            Mở bản trên thuvienphapluat.vn
          </a>
        )}
      </div>
      {publicMode ? (
        <p className="muted">Bản công khai không hiển thị toàn văn. Xem văn bản đầy đủ qua liên kết ở trên.</p>
      ) : (
        <div className="fulltext" ref={box}>
          {text === null && <p className="muted">Đang tải toàn văn…</p>}
          {text === "" && <p className="muted">Không có toàn văn.</p>}
          {lines.map((line, i) => {
            const m = line.match(/^\s*Điều\s+(\d+[a-zđ]?)\s*[.:]/);
            const hit = m && dieu && m[1] === String(dieu);
            return (
              <p key={i} data-dieu={m?.[1]} className={hit ? "hit" : undefined}>
                {line}
              </p>
            );
          })}
        </div>
      )}
    </div>
  );
}

export default function SidePanel({
  panel,
  publicMode,
  onOpen,
  onClose,
}: {
  panel: Panel;
  publicMode: boolean;
  onOpen: (p: Panel) => void;
  onClose: () => void;
}) {
  if (!panel) {
    return (
      <div className="panel-empty muted">
        <p>Bấm vào một trích dẫn hoặc một điều trên cây để xem nguyên văn ở đây.</p>
      </div>
    );
  }
  return (
    <div className="panel-inner">
      <button className="close" onClick={onClose} aria-label="Đóng">
        ✕
      </button>
      {panel.kind === "dieu" ? (
        <DieuView id={panel.id} cauHoi={panel.cauHoi} phien={panel.phien} onOpen={onOpen} />
      ) : (
        <VanBanView id={panel.id} dieu={panel.dieu} publicMode={publicMode} onOpen={onOpen} />
      )}
    </div>
  );
}
