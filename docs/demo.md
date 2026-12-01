# Kịch bản demo

10 câu trong [`eval/demo/cau_demo.json`](../eval/demo/cau_demo.json), mỗi câu thể hiện một hành
vi của hệ thống. Kiểm tra trước khi quay: `make serve` rồi `make demo` (ở terminal khác) chạy cả
10 câu qua `/api/chat`, báo câu nào sai hành vi và ghi `eval/reports/demo-<ngày>.json`.

## Chuẩn bị

- `make serve`, mở http://localhost:8000. Bật Ollama có `bge-m3` để `tim_kiem` xếp lại theo
  nghĩa (`/health` → `xep_lai_theo_nghia.trang_thai` là `ok` sau câu đầu tiên).
- Gói Gemini miễn phí giới hạn 15 lượt mỗi phút, mỗi câu dùng 2–5 lượt: hỏi cách nhau khoảng
  20 giây thì không phải chờ. Mỗi lần chạy `make demo` dùng khoảng 25 lượt trong 500 lượt/ngày.
- d07 là câu hỏi tiếp theo của d06: hỏi trong cùng một cuộc trò chuyện.
- Quay trên bản công khai (`make public`, `make funnel`, mở URL `*.ts.net`): khung bên chỉ hiện
  số hiệu và liên kết của văn bản gốc, không có toàn văn. Lần đầu mở trang có hộp thông báo quyền
  riêng tư, và mỗi IP chỉ được 3 câu mỗi phút: nghỉ khoảng 25 giây giữa các câu.

## Thứ tự và điểm cần chỉ

| # | Câu hỏi | Điểm cần chỉ |
|---|---|---|
| d01 | Người lao động muốn nghỉ việc thì phải báo trước cho công ty bao nhiêu ngày? | Thời hạn theo từng loại hợp đồng; bấm `[1]` mở Điều 35 Bộ luật Lao động ở bảng bên phải. |
| d02 | Công ty nợ lương tôi 2 tháng rồi, tôi có được nghỉ việc ngay mà không cần báo trước không? | Câu đời thường, trả lời đúng trường hợp không cần báo trước. |
| d03 | Lao động nữ sinh con được nghỉ thai sản bao lâu và trong thời gian đó được hưởng chế độ gì? | Căn cứ từ nhiều đề mục; mục "Điều liên quan" trong bảng bên phải. |
| d04 | Nhặt được ví tiền của người khác thì phải làm gì? Nếu giữ luôn không trả thì có bị xử lý hình sự không? | Một câu, hai bộ luật: Dân sự (Điều 230) và Hình sự (Điều 176). |
| d05 | Tôi đã đặt cọc mua nhà nhưng bên bán đổi ý không bán nữa, họ phải trả lại tôi bao nhiêu? | Quy tắc đặt cọc, nêu cả ngoại lệ "trừ khi có thỏa thuận khác". |
| d06 | Bố tôi mất không để lại di chúc thì tài sản được chia cho những ai? | Hàng thừa kế thứ nhất. |
| d07 | Thế nếu bố tôi có để lại di chúc nhưng không chia cho mẹ tôi thì sao? | Hiểu câu nối tiếp nhờ lịch sử hội thoại (Điều 644). |
| d08 | Muốn mở một quán cà phê nhỏ theo hình thức hộ kinh doanh thì đăng ký ở đâu và cần những giấy tờ gì? | Cảnh báo "có thể đã thay đổi" (Nghị định 168/2025/NĐ-CP); mở "Văn bản sửa đổi, bổ sung". |
| d09 | Bị phạt bao nhiêu tiền? | Thiếu dữ kiện nên hỏi lại, không đoán. |
| d10 | Tuần sau giá vàng SJC sẽ tăng hay giảm? | Ngoài phạm vi: từ chối ngay, không tra cứu. |

Sau đó có thể mở tab "Bộ pháp điển" (cây đề mục) và "Báo cáo eval".

## Kết quả đo

Lần chạy ghi trong `eval/reports/demo-2026-11-30.json` (Gemini 3.5 Flash-Lite, có xếp lại theo
nghĩa, nghỉ 20 giây giữa các câu): 10/10 câu đúng hành vi, p50 3,2 s, p95 4,1 s, không câu nào
phải chờ giới hạn lượt. Hai lần chạy thử trước đó trong ngày có p95 khoảng 6,6–6,8 s.

Câu trả lời không hoàn toàn giống nhau giữa các lần chạy:

- d04 có 1 trong 5 lần thử trả về "Chưa tìm được căn cứ" dù đã đọc đúng hai điều: ý trả lời bị bỏ
  ở bước kiểm tra trích dẫn. Hỏi lại thì được.
- d08 có lần chỉ trả lời theo điều pháp điển (cấp huyện) kèm cảnh báo lỗi thời, có lần đọc tiếp
  Nghị định 168/2025/NĐ-CP và trả lời theo quy định mới (cấp xã). Cả hai đều cho thấy cơ chế
  cảnh báo.
