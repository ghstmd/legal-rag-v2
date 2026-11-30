# Duyệt bộ eval

Duyệt bằng mô hình ngôn ngữ ngày 30/11/2026, chưa có người kiểm lại. Mỗi câu có
`"duyet": true/false`, `"nguoi_duyet": "model"` và, khi bị bỏ hoặc còn điểm đáng ngờ,
`"ghi_chu_duyet"` nêu lý do. Câu nào người kiểm lại thì đổi `nguoi_duyet` cho đúng.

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

Kiến thức pháp luật dùng khi duyệt là của một mô hình ngôn ngữ và có thể sai. Nên có người kiểm lại
một mẫu ngẫu nhiên và ghi tỷ lệ đồng ý vào đây.

Chạy eval chỉ trên câu đã giữ: `uv run python -m eval.run_eval --che-do fts --chi-da-duyet`.
