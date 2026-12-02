import type { Usage } from "../types";

/** Dòng nhỏ dưới ô nhập: còn bao nhiêu câu hôm nay, khi nào làm mới, hệ thống sắp hết lượt chưa. */
export default function UsageLine({ u }: { u: Usage | null }) {
  if (!u) return null;
  const parts: string[] = [];
  const { ip, phien, he_thong: sys } = u;
  if (ip.gioi_han_ngay !== null && ip.hom_nay !== null) {
    parts.push(`Còn ${Math.max(0, ip.gioi_han_ngay - ip.hom_nay)}/${ip.gioi_han_ngay} câu hôm nay`);
  }
  if (phien.gioi_han !== null) {
    parts.push(`hội thoại này còn ${Math.max(0, phien.gioi_han - phien.da_dung)} câu`);
  }
  if (!u.cong_khai && sys.con_lai !== null) parts.push(`Gemini còn ${sys.con_lai} lượt hôm nay`);
  if (parts.length) parts.push(`làm mới lúc ${u.lam_moi_luc}`);
  const low = sys.het || (sys.du_tru !== null && sys.con_lai !== null && sys.con_lai < sys.du_tru + 60);
  return (
    <p className="usage-line" aria-live="polite">
      {parts.join(" · ")}
      {low && (
        <span className="usage-warn">
          {sys.het
            ? " · Hệ thống đã hết lượt hôm nay, câu mới sẽ bị từ chối."
            : " · Hệ thống sắp hết lượt hôm nay."}
        </span>
      )}
    </p>
  );
}
