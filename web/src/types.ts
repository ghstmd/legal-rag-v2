export interface Stale {
  co_the_loi_thoi: boolean;
  muc: "manh" | "yeu" | null;
  ly_do: { loai: string; van_ban?: string; so_hieu?: string; tinh_trang?: string }[];
}

export interface Citation {
  id: string;
  loai: "dieu" | "van_ban";
  ten: string;
  duong_dan?: string | null;
  url?: string | null;
  loi_thoi?: Stale | null;
}

export interface Step {
  tool: string;
  args?: Record<string, unknown>;
  tom_tat?: string;
  ms?: number;
  xong?: boolean;
}

export interface WebResult {
  url: string;
  tieu_de?: string | null;
  ngay?: string | null;
}

export interface FinalAnswer {
  query_id: number;
  loai: "tra_loi" | "hoi_lai" | "tu_choi";
  markdown: string;
  canh_bao: string[];
  cau_hoi_lai: string | null;
  lua_chon: string[];
  trich_dan: Citation[];
  nguon_web: WebResult[];
  ui: { loai: string; doc_id: string; dieu?: string | null }[];
  thong_ke: { buoc: number; llm_calls: number; tokens_in: number; tokens_out: number; ms: number };
  model: string;
  loi: string | null;
}

export interface Message {
  id: string;
  role: "user" | "assistant";
  text: string;
  steps?: Step[];
  final?: FinalAnswer;
  error?: string;
  /** Câu bị từ chối vì giới hạn (hỏi quá nhanh, hết lượt hôm nay…): không phải lỗi hệ thống. */
  notice?: string;
  pending?: boolean;
  feedback?: FeedbackState;
}

/** Phản hồi đã gửi cho một câu trả lời (lưu cùng lịch sử để hiện lại và sửa). */
export interface FeedbackState {
  dung: boolean;
  ly_do: string[];
  ghi_chu?: string;
}

export interface Conversation {
  id: string;
  /** Mã phiên gửi lên máy chủ: mỗi hội thoại một mã (để gửi phản hồi từ tab khác và tự xóa hội
   *  thoại trên máy chủ). Hội thoại tạo trước khi có trường này dùng mã của tab. */
  sessionId?: string;
  title: string;
  messages: Message[];
  updated: number;
}

export interface TreeNode {
  id: string;
  loai: "chu_de" | "de_muc" | "chuong" | "dieu";
  ten: string;
  tom_tat?: string | null;
  so_con?: number;
}

export interface DieuDetail {
  id: string;
  ten: string;
  so_hieu: string;
  noi_dung: string;
  ghi_chu_nguon: string | null;
  url_phap_dien: string | null;
  breadcrumb: { id: string; ten: string }[];
  van_ban_nguon: { id: string; so_hieu: string; loai: string; ten: string; url: string; vai_tro: string; dieu?: string }[];
  lien_quan: { id: string; ten: string; dieu?: string }[];
  loi_thoi: Stale | null;
}

export interface VanBanDetail {
  id: string;
  so_hieu: string | null;
  loai: string | null;
  title: string;
  ngay_ban_hanh: string | null;
  tinh_trang: string | null;
  url: string | null;
  co_toan_van: boolean;
  bi_tac_dong_boi: { id: string; so_hieu: string; loai: string; loai_canh: string }[];
  tac_dong_toi: { id: string; so_hieu: string; loai: string; loai_canh: string }[];
}

export interface Health {
  du_lieu_tinh_den: string;
  nguon: string;
  llm: { provider: string; model: string; con_lai: number | null; han_muc: number | null };
  llm_san_sang: boolean;
  /** Chế độ công khai: không có toàn văn văn bản gốc, có hộp thông báo quyền riêng tư. */
  cong_khai?: boolean;
  turnstile_site_key?: string | null;
}

/** `cauHoi`: mở từ trích dẫn của câu trả lời này (để báo trích dẫn sai). */
/** GET /api/luot: lượt còn lại của người đang hỏi. Trường null khi không áp dụng (chạy local). */
export interface Usage {
  cong_khai: boolean;
  ip: { phut: number | null; gioi_han_phut: number | null; hom_nay: number | null; gioi_han_ngay: number | null };
  phien: { da_dung: number; gioi_han: number | null };
  he_thong: { con_lai: number | null; du_tru: number | null; het: boolean };
  lam_moi_luc: string;
}

export type Panel =
  | { kind: "dieu"; id: string; cauHoi?: number; phien?: string }
  | { kind: "van_ban"; id: string; dieu?: string | null }
  | null;
