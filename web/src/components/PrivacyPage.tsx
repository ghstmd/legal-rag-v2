const ISSUES = "https://github.com/ghstmd/legal-rag-v2/issues";

export default function PrivacyPage() {
  return (
    <section className="page">
      <h1>Quyền riêng tư</h1>
      <p>
        Đây là bản demo của một dự án cá nhân. Trang này nói rõ hệ thống lưu gì về câu hỏi của bạn, lưu bao lâu và cách xin
        xóa.
      </p>
      <h2>Câu hỏi đi đâu</h2>
      <p>
        Câu hỏi được gửi tới Google Gemini (gói miễn phí) để trả lời. Với gói miễn phí, Google có thể dùng dữ liệu gửi lên
        để cải thiện sản phẩm. Vì vậy, đừng nhập thông tin cá nhân như họ tên, số giấy tờ, địa chỉ hay số điện thoại.
      </p>
      <h2>Lưu gì</h2>
      <ul>
        <li>Câu hỏi, câu trả lời và các bước tra cứu, gắn với một mã phiên ngẫu nhiên của tab trình duyệt.</li>
        <li>Phản hồi bạn gửi (đúng hoặc sai, ghi chú nếu có).</li>
        <li>
          Không lưu địa chỉ IP. Để giới hạn số câu mỗi người, IP chỉ được băm kèm một chuỗi ngẫu nhiên đổi mỗi ngày và chỉ
          giữ trong bộ nhớ máy chủ.
        </li>
        <li>Lịch sử hỏi đáp hiện ở cột trái chỉ nằm trong trình duyệt của bạn; xóa dữ liệu trang web là mất.</li>
      </ul>
      <h2>Lưu bao lâu</h2>
      <p>
        Câu hỏi, câu trả lời, các bước tra cứu và phản hồi được giữ tối đa 90 ngày rồi tự động xóa. Nếu một phản hồi được
        dùng để bổ sung bộ câu kiểm thử, câu hỏi gốc vẫn bị xóa sau 90 ngày; chỉ giữ bản đã được người duyệt bỏ thông tin
        cá nhân.
      </p>
      <h2>Xóa</h2>
      <p>
        Bấm ✕ cạnh một hội thoại ở cột Lịch sử (hoặc "Xóa toàn bộ lịch sử") để xóa hội thoại đó khỏi trình duyệt và xóa
        luôn các câu hỏi, câu trả lời, phản hồi của nó trên máy chủ.
      </p>
      <p>
        Nếu hội thoại không còn trong trình duyệt (đã xóa dữ liệu trang web, đổi máy), tạo một issue tại{" "}
        <a href={ISSUES} target="_blank" rel="noreferrer">
          github.com/ghstmd/legal-rag-v2/issues
        </a>
        , ghi ngày giờ bạn hỏi và vài từ đầu của câu hỏi. Đừng dán lại thông tin nhạy cảm vào issue.
      </p>
      <h2>Giới hạn</h2>
      <p>Nội dung do AI tạo, không phải tư vấn pháp lý.</p>
    </section>
  );
}
