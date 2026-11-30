import { useEffect, useState } from "react";
import { api, type EvalReport } from "../api";

const COLS = ["so_cau", "recall@5", "recall@20", "mrr", "trich_dan_precision", "trich_dan_recall", "hanh_vi_dung", "y_chinh_dung", "p50_ms", "p95_ms"];
const fmt = (v: number | undefined) =>
  v === undefined || v === null ? "–" : Number.isInteger(v) || v >= 10 ? Math.round(v).toString() : v.toFixed(3);

export default function EvalPage() {
  const [reports, setReports] = useState<Record<string, EvalReport> | null>(null);
  const [err, setErr] = useState<string | null>(null);
  useEffect(() => {
    api.evalReports().then(setReports).catch((e: Error) => setErr(e.message));
  }, []);
  return (
    <section className="page">
      <h1>Báo cáo eval</h1>
      <p className="muted">
        Bộ eval 300 câu chia 6 nhóm. Truy xuất đo Recall@k và MRR theo điều vàng; câu trả lời đo độ chính xác trích dẫn và
        hành vi (trả lời, hỏi lại, từ chối).
      </p>
      {err && <p className="error">{err}</p>}
      {reports && Object.keys(reports).length === 0 && <p>Chưa có báo cáo.</p>}
      {reports &&
        Object.entries(reports).map(([mode, r]) => {
          const cols = COLS.filter((c) => c in r.chi_so.tong);
          return (
            <div key={mode} className="report">
              <h2>{mode}</h2>
              <p className="muted small">
                commit {r.commit} · {r.ngay.slice(0, 10)} · {r.so_cau} câu (đã duyệt {r.so_cau_da_duyet})
                {r.model ? ` · ${r.provider}/${r.model} · ${r.prompt}` : ""}
              </p>
              <div className="table-wrap">
                <table>
                  <thead>
                    <tr>
                      <th>Nhóm</th>
                      {cols.map((c) => (
                        <th key={c}>{c}</th>
                      ))}
                    </tr>
                  </thead>
                  <tbody>
                    {[["tổng", r.chi_so.tong] as const, ...Object.entries(r.chi_so.theo_nhom)].map(([g, b]) => (
                      <tr key={g}>
                        <td>{g}</td>
                        {cols.map((c) => (
                          <td key={c}>{fmt(b[c])}</td>
                        ))}
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            </div>
          );
        })}
    </section>
  );
}
