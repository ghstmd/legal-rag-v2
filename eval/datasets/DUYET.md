# Duyệt bộ eval

Duyệt bằng mô hình ngôn ngữ ngày 30/11/2026. Ngày 02/12/2026, chủ dự án kiểm lại cả 300 câu và
đồng ý với mọi quyết định giữ hay bỏ. Mỗi câu có các trường sau:
- `"duyet": true/false`;
- `"nguoi_duyet": "model"`: ai ra quyết định ban đầu;
- `"nguoi_kiem_lai": "chu_du_an"`: ai kiểm lại;
- `"ghi_chu_duyet"`: lý do, khi câu bị bỏ hoặc còn điểm đáng ngờ.

Câu mới (ví dụ từ `make phan-hoi-eval`) ghi đúng người duyệt và người kiểm lại của câu đó.

| Bộ | Số câu | Giữ | Bỏ |
|---|---|---|---|
| `hdpl_v0` | 100 | 69 | 31 |
| `hdpl_v1` | 110 | 76 | 34 |
| `loi_thoi_v1` | 30 | 16 | 14 |
| `tu_viet_v1` | 60 | 53 | 7 |
| **Tổng** | 300 | 214 | 86 |

## Cách duyệt

- Câu hdpl: đọc câu hỏi, tên Điều vàng và ý chính; đo mức trùng cụm hai âm tiết giữa ý chính và nội
  dung Điều vàng (xuất từ `legal.db`); đọc kỹ nội dung Điều ở những câu có độ trùng thấp. Không đọc
  toàn văn mọi Điều.
- Một câu được giữ khi câu hỏi rõ, Điều vàng trả lời được câu hỏi, và ý chính đúng với Điều vàng.
- Câu lỗi thời: bỏ câu có tên điều quá chung ("hiệu lực thi hành", "phạm vi điều chỉnh"…). Câu giữ
  lại vẫn chứa nguyên tên điều nên truy xuất dễ hơn thực tế.
- Câu hỏi lại: bỏ câu trả lời được bằng quy tắc chung kèm điều kiện, để không phạt agent trả lời đúng.

## Lý do bỏ thường gặp

- Không phải câu hỏi pháp luật (giá xăng, chỉnh lề Word, lịch sử, địa lý…).
- Hỏi thông tin không nằm trong nội dung Điều nào: số chương và điều của luật, mẫu biểu và mã ngành ở
  phụ lục, nghị quyết của Đảng, dự thảo luật.
- Câu hỏi hai vế mà Điều vàng chỉ trả lời một vế.
- Ý chính sai, lạc đề, đã lỗi thời (lương cơ sở cũ) hoặc là một câu hỏi.

## Giới hạn

Quyết định ban đầu dựa trên kiến thức pháp luật của một mô hình ngôn ngữ. Lần kiểm lại của chủ dự
án không thấy câu nào cần đổi; điều vàng lấy từ hdpl vẫn có thể thiếu, nên một điều được trích mà
không có trong danh sách vàng chưa chắc đã sai.

Chạy eval chỉ trên câu đã giữ: `uv run python -m eval.run_eval --che-do fts --chi-da-duyet`.
