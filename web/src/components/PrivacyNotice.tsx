import { useEffect, useRef } from "react";

/** Hộp thông báo ở lần đầu mở trang (chế độ công khai). Đóng thì nhớ trong localStorage. */
export default function PrivacyNotice({ onClose }: { onClose: () => void }) {
  const button = useRef<HTMLButtonElement>(null);
  useEffect(() => {
    button.current?.focus();
  }, []);
  return (
    <div className="modal-backdrop">
      <div className="modal" role="dialog" aria-modal="true" aria-labelledby="privacy-title">
        <h2 id="privacy-title">Trước khi hỏi</h2>
        <p>
          Câu hỏi của bạn được gửi tới Google Gemini (gói miễn phí). Với gói này, Google có thể dùng dữ liệu gửi lên để cải
          thiện sản phẩm. <b>Đừng nhập thông tin cá nhân</b> như họ tên, số giấy tờ, địa chỉ hay số điện thoại.
        </p>
        <p>Nội dung do AI tạo, không phải tư vấn pháp lý.</p>
        <p className="muted small">
          Trang này lưu gì và cách xin xóa: <a href="#quyen-rieng-tu">Quyền riêng tư</a>.
        </p>
        <div className="modal-actions">
          <button ref={button} onClick={onClose}>
            Đã hiểu
          </button>
        </div>
      </div>
    </div>
  );
}
