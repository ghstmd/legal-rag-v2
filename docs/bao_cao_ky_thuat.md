# Báo cáo kỹ thuật ngắn

## Bài toán

Trả lời câu hỏi pháp luật tiếng Việt với trích dẫn tới từng Điều, chạy trên một laptop (RTX 4060
8 GB), không crawl, không vector DB ở bản đầu, chi phí LLM gần bằng 0 (gói miễn phí của Gemini).

## Dữ liệu: những gì khảo sát thấy

| Phát hiện | Cách xử lý |
|---|---|
| `tree_nodes` có 245 nút = 43 chủ đề + 202 đề mục; `ontology_topics` thiếu chủ đề 13 "Giáo dục, đào tạo" | Nạp cả 43 chủ đề; báo cáo build ghi rõ |
| `article_id` trùng (198 khóa, 133 khóa trùng ngay trong một đề mục) | Khóa điều là `record_id`; phân giải tham chiếu theo tên điều, rồi cùng đề mục, cùng chủ đề; còn mơ hồ thì không nối |
| Số La Mã của chương trùng trong cùng đề mục (313 lần) | Id chương theo thứ tự xuất hiện |
| `doc_number` của vbpl là slug URL, `title` là slug không dấu | Số hiệu lấy từ dòng "Số:" ở đầu toàn văn, chịu được khoảng trắng vỡ kiểu OCR ("1 45/2020 /N Đ -CP") |
| Một số hiệu ứng với nhiều dòng (bản sao, Luật và Nghị quyết cùng số, văn bản hợp nhất) | Lọc theo loại văn bản, gộp bản sao trùng toàn văn; còn nhiều thì mơ hồ |
| `citations` của vbpl không có loại quan hệ; `parent_acts` gần như trống | Không dùng làm cạnh; quan hệ lấy từ ghi chú nguồn pháp điển, trích yếu mở đầu bằng động từ, điều khoản hiệu lực |
| Cột `citations` của hdpl: điều không kèm tên luật, văn bản không kèm số điều | Tách trích dẫn thẳng từ câu trả lời, nối qua cạnh `NGUON` |

Kết quả: 97,6% ghi chú nguồn của điều nối được tới văn bản gốc; 5.870 văn bản; khoảng 118 nghìn
cạnh. Báo cáo build: `eval/reports/build-<ngày>.json`.

## Thiết kế

- **Một loại lưu trữ:** SQLite. `legal.db` mở chỉ đọc (`immutable=1`), `logs.db` cho log, đếm lượt
  và cache LLM.
- **Graph tự viết** (`engine/graph.py`): cây và cạnh trong dict, BFS có chống vòng lặp; test đối
  chiếu với recursive CTE.
- **Tìm kiếm** (`engine/search.py`): FTS5 với `bm25(5, 1, 2)` trên tên, nội dung, đường dẫn; truy
  vấn là các cụm hai âm tiết và âm tiết đơn nối bằng OR, sau khi bỏ cụm hỏi đáp và mở rộng bằng
  bảng đồng nghĩa. Không cần thư viện tách từ.
- **Agent** (`agent/loop.py`): vòng lặp gọi tool với ngân sách (8 bước, 40 nghìn token đầu vào, 12
  lượt LLM). Câu trả lời là JSON gồm các ý và id; `agent/citations.py` kiểm tra bằng code rằng mọi
  id đã được đọc trong phiên, mọi ý về luật có căn cứ. Sai thì cho model sửa một lần, còn sai thì
  bỏ ý và nói rõ.
- **Cờ lỗi thời:** chỉ dựa trên quan hệ tìm trong toàn văn vbpl (thay thế, bãi bỏ, sửa đổi) mà ghi
  chú nguồn của điều chưa nhắc tới, cộng tình trạng "Hết hiệu lực" khi có. Tính cả sửa đổi trong
  ghi chú pháp điển thì 42% điều bị gắn cờ, trong khi pháp điển đã cập nhật chúng.
- **Lớp LLM** (`agent/llm.py`): một interface cho Gemini (REST, giữ nguyên part gốc để gửi lại
  `thoughtSignature`), Claude, Ollama; đếm lượt theo ngày giờ Thái Bình Dương, tự chuyển sang Ollama
  khi hết lượt, cache theo nội dung lời gọi để chạy lại eval không tốn lượt.
- **Tóm tắt nút** (`pipeline/summarize_nodes.py`): Qwen2.5 7B trên GPU tóm tắt đề mục và chương từ
  tên các mục con; chỉ để điều hướng khi duyệt cây, không làm căn cứ.

## Eval

300 câu, 6 nhóm (xem README). 100 câu đầu đã duyệt tay. Baseline chỉ FTS (240 câu có điều vàng):

| Nhóm | Recall@5 | Recall@20 | MRR |
|---|---|---|---|
| tổng | 0,399 | 0,554 | 0,530 |
| don_gian | 0,383 | 0,541 | 0,576 |
| doi_thuong | 0,432 | 0,622 | 0,453 |
| nhieu_de_muc | 0,279 | 0,377 | 0,487 |
| loi_thoi | 0,567 | 0,733 | 0,528 |

Baseline agent trên 60 câu rút gọn, chạy hoàn toàn local bằng Ollama `qwen2.5:7b-instruct`
(model chấm cũng là Qwen nên điểm ý chính chỉ để tham khảo):

| Chỉ số | Trước gợi ý | Sau gợi ý |
|---|---|---|
| Recall@20 (điều agent đã thấy) | 0,210 | 0,412 |
| MRR | 0,189 | 0,402 |
| Precision trích dẫn | 0,473 | 0,502 |
| Hành vi đúng (trả lời / hỏi lại / từ chối) | 0,717 | 0,733 |
| Ý chính đúng (model chấm) | 0,213 | 0,330 |
| p50 / p95 | 7,2 s / 52 s | 8,6 s / 23 s |

"Gợi ý" là phản hồi khi trích dẫn sai: nếu model trả lời mà chưa đọc điều nào, phản hồi chỉ rõ các
id đã tìm thấy cần đọc bằng `doc_dieu` (hoặc nhắc gọi `tim_kiem` khi chưa tra gì). Model 7B
thường trả lời ngay không tra cứu (trung bình 1,2 bước), không bao giờ gọi `hoi_lai` (0/6 câu) và
kém FTS đơn thuần ở truy xuất. Kết quả với Gemini (model mặc định) cần chạy `make eval-quick` khi
có khóa; báo cáo cập nhật trong `eval/reports/BAO_CAO.md`.

## Giới hạn đã biết

- Bản pháp điển trên HF không có ghi chú nguồn cho một số luật mới (ví dụ Luật Đầu tư 2020), nên
  câu hỏi về các luật đó không có điều vàng và bị loại khỏi bộ eval tự động.
- Trích yếu văn bản giữ nguyên chữ hoa như bản gốc; đôi khi lẫn tên cơ quan ban hành.
- Câu eval nhóm lỗi thời dựng theo mẫu từ tên điều; các bộ ngoài `hdpl_v0` chưa duyệt tay.
- Mức đồng ý của model chấm với chấm tay cần 50 câu chấm tay (`python -m eval.judge mau`).
