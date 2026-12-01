export default function AboutPage({ asOf, publicMode }: { asOf: string; publicMode: boolean }) {
  return (
    <section className="page">
      <h1>Giới thiệu</h1>
      <p>
        Trợ lý hỏi đáp pháp luật tiếng Việt{publicMode ? ", bản demo của một dự án cá nhân" : ", chạy trên máy cá nhân"}.
        Một agent tự chọn công cụ để tra Bộ pháp điển (Bộ Tư pháp) và văn bản gốc, rồi trả lời kèm trích dẫn tới từng
        Điều. Trích dẫn được kiểm tra bằng code: chỉ những
        điều agent đã thực sự đọc mới được trích.
      </p>
      <h2>Dữ liệu</h2>
      <ul>
        <li>Bộ pháp điển: cây chủ đề, đề mục, chương, điều; dữ liệu tính đến {asOf}.</li>
        <li>Văn bản gốc: lấy từ bộ dữ liệu thuvienphapluat.vn trên Hugging Face, chỉ những văn bản pháp điển nhắc tới.</li>
        <li>
          Điều có thể đã bị văn bản mới hơn thay thế, bãi bỏ hoặc sửa đổi được gắn cảnh báo màu vàng. Cờ này chỉ dựa trên
          quan hệ tìm được trong dữ liệu, không thay cho việc kiểm tra hiệu lực.
        </li>
      </ul>
      <h2>Giới hạn</h2>
      <p>
        Nội dung do AI tạo, không phải tư vấn pháp lý. Không trả lời về văn bản riêng của địa phương, không tư vấn hay soạn
        hồ sơ cho vụ việc cụ thể.
      </p>
    </section>
  );
}
