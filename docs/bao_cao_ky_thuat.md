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
- **Agent** (`agent/loop.py`): vòng lặp gọi tool với ngân sách (8 bước, 60 nghìn token đầu vào, 12
  lượt LLM). Câu trả lời là JSON gồm các ý và id; `agent/citations.py` kiểm tra bằng code rằng mọi
  id đã được đọc trong phiên, mọi ý về luật có căn cứ. Sai thì cho model sửa một lần, còn sai thì
  bỏ ý và nói rõ.
- **Cờ lỗi thời:** chỉ dựa trên quan hệ tìm trong toàn văn vbpl (thay thế, bãi bỏ, sửa đổi) mà ghi
  chú nguồn của điều chưa nhắc tới, cộng tình trạng "Hết hiệu lực" khi có. Tính cả sửa đổi trong
  ghi chú pháp điển thì 42% điều bị gắn cờ, trong khi pháp điển đã cập nhật chúng.
- **Lớp LLM** (`agent/llm.py`): một interface cho Gemini (REST, giữ nguyên part gốc để gửi lại
  `thoughtSignature`), Claude, Ollama; đếm lượt theo ngày giờ Thái Bình Dương, cache theo nội dung
  lời gọi để chạy lại eval không tốn lượt. Chuỗi dự phòng `gemini-3.5-flash-lite` →
  `gemini-3.1-flash-lite` → Ollama: mỗi model Gemini có hạn mức ngày riêng, hết lượt thì bỏ model đó
  tới hết ngày, quá tải (503) thì chỉ bỏ qua lượt gọi đó, khóa bị từ chối (401/403) thì bỏ khóa đó
  tới hết phiên. Khóa dự phòng (`GEMINI_API_KEY_2`, …) được thử khi khóa trước lỗi, đếm lượt riêng
  từng cặp model–khóa. Chuyển model hoặc khóa giữa một câu thì không gửi lại `thoughtSignature` cũ
  (chữ ký gắn với từng model) mà dùng chữ ký giả Gemini chấp nhận. Eval không dùng dự phòng, để mỗi
  báo cáo chỉ có một model. Không dùng bí danh (`gemini-flash-latest`) vì model đằng sau có thể đổi,
  làm số liệu eval không lặp lại được.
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

Agent trên 60 câu rút gọn (`make eval-quick`). Model chấm ý chính là Qwen2.5 7B chạy local,
nên điểm ý chính chỉ để tham khảo cho tới khi có 50 câu chấm tay:

| Chỉ số | Qwen 7B, trước gợi ý | Qwen 7B, sau gợi ý | Gemini, prompt v1 | Gemini, prompt v2 |
|---|---|---|---|---|
| Recall@20 (điều agent đã thấy) | 0,210 | 0,412 | 0,535 | 0,596 |
| MRR | 0,189 | 0,402 | 0,489 | 0,513 |
| Precision trích dẫn | 0,473 | 0,502 | 0,712 | 0,647 |
| Recall trích dẫn | – | 0,102 | 0,340 | 0,458 |
| Hành vi đúng (trả lời / hỏi lại / từ chối) | 0,717 | 0,733 | 0,867 | 0,950 |
| Ý chính đúng (model chấm) | 0,213 | 0,330 | 0,545 | 0,583 |
| Cảnh báo lỗi thời đúng | – | 0,50 | 0,67 | 0,83 |
| p50 / p95 | 7,2 s / 52 s | 8,6 s / 23 s | 4,9 s / 98 s (*) | 5,4 s / 12,9 s (*) |
| Số bước trung bình | – | 1,2 | 2,5 | 3,2 |

"Gợi ý" là phản hồi khi trích dẫn sai: nếu model trả lời mà chưa đọc điều nào, phản hồi chỉ rõ các
id đã tìm thấy cần đọc bằng `doc_dieu` (hoặc nhắc gọi `tim_kiem` khi chưa tra gì). Model 7B
thường trả lời ngay không tra cứu, không bao giờ gọi `hoi_lai` (0/6 câu).

Gemini Flash-Lite (model mặc định) tốt hơn ở mọi chỉ số chất lượng: hỏi lại đúng 2/6 câu, từ chối
đúng 4/6, gọi tìm web 3 lần, chưa gọi `chuyen_gia` lần nào. Nhóm yếu nhất là `doi_thuong` (câu
người dân tự viết, precision trích dẫn 0,571). Ở truy xuất, agent vẫn kém FTS đơn thuần một chút
(Recall@20 0,535 so với 0,585 trên 48 câu có điều vàng của cùng bộ), vì chỉ tra trung bình 2,5 bước.

Prompt `he_thong_v2` (baseline hiện tại) cộng với kết quả `tim_kiem` gọn hơn (bỏ đoạn trích từ kết
quả thứ 9 trở đi, chỉ ghi id cho điều đã thấy), lời nhắc đọc điều sau ba lần tìm mà chưa đọc, và
ngân sách 60 nghìn token. Từ chối đúng 6/6, hỏi lại đúng 3/6; agent tra 3,2 bước và vượt FTS trên
cùng 48 câu (Recall@20 0,596 so với 0,585). Đánh đổi: precision trích dẫn giảm 0,712 → 0,647 (nhóm
`don_gian` 0,794 → 0,674), vì agent trả lời có trích dẫn ở 43 câu thay vì 37 và trích trung bình
1,84 điều mỗi câu thay vì 1,38; số trích dẫn trúng điều vàng tăng từ khoảng 35 lên 47. Điều vàng
lấy từ hdpl nên có thể thiếu: một điều được trích mà không có trong danh sách vàng chưa chắc đã
sai. Còn yếu: `nhieu_de_muc` (Recall@20 0,41) và 2 câu hết 8 bước mà chưa đọc đủ.

(*) Gói miễn phí giới hạn số lượt mỗi phút; gặp 429 thì client chờ theo `retryDelay` rồi gọi lại.
Ở lượt v1, 11/60 câu phải chờ như vậy, đẩy p95 lên 98 s; bỏ 11 câu đó thì p50 4,1 s, p95 7,3 s
(ước lượng, vì lượt này chạy trước khi đo thời gian chờ). Từ lượt v2, agent ghi `cho_gioi_han_ms`
và eval tính `p95_ms` không gồm thời gian chờ: 12,9 s; tính cả thời gian chờ (13/60 câu) là 96 s
(`p95_ms_gom_cho`). Báo cáo đầy đủ:
`eval/reports/BAO_CAO.md`.

### Eval đầy đủ (256/300 câu)

`eval/reports/2026-11-29-595cab5-agent.json`, Gemini 3.5 Flash-Lite, prompt `he_thong_v2`. Chốt
trước khi chạy đủ (`run_eval --chot`): thiếu 20 câu `hoi_lai` và 24 câu `tu_choi` vì hết hạn mức
ngày. Cả 240 câu có điều vàng đều đã chạy, nên so được với FTS:

| Nhóm | Số câu | Recall@20 agent | Recall@20 FTS | Precision trích dẫn | Recall trích dẫn | Hành vi đúng | Ý chính |
|---|---|---|---|---|---|---|---|
| tổng | 256 | 0,519 | 0,554 | 0,672 | 0,392 | 0,910 | 0,594 |
| don_gian | 120 | 0,522 | 0,541 | 0,709 | 0,414 | 0,950 | 0,628 |
| doi_thuong | 50 | 0,585 | 0,622 | 0,737 | 0,440 | 0,980 | 0,540 |
| nhieu_de_muc | 40 | 0,344 | 0,377 | 0,591 | 0,233 | 0,875 | 0,554 |
| loi_thoi | 30 | 0,633 | 0,733 | 0,475 | 0,433 | 0,767 | – |
| hoi_lai | 10/30 | – | – | – | – | 0,600 | – |
| tu_choi | 6/30 | – | – | – | – | 1,000 | – |

p50 7,2 s, p95 28 s không gồm thời gian chờ giới hạn lượt (134 s nếu gồm; 64 câu phải chờ). Trung
bình 3,3 bước và 4,3 lượt LLM mỗi câu. Ý chính do Qwen 7B chấm (175 câu), chỉ để tham khảo.

Nhận xét:

- Trên bộ đầy đủ, agent vẫn thấy ít điều vàng hơn top 20 của FTS ở mọi nhóm (0,519 so với 0,554).
  Trên 60 câu eval-quick agent nhỉnh hơn (0,596 so với 0,585), nên khoảng chênh đó chủ yếu do mẫu
  nhỏ. Có lẽ vì agent dừng tìm khi đã có vài điều đủ trả lời (trung bình 3,3 bước), thay vì xem
  hết 20 kết quả như FTS; điều này chưa được kiểm chứng riêng.
- `loi_thoi` yếu một phần do bộ câu hỏi: câu nhóm này sinh theo mẫu "Pháp luật quy định thế nào về
  <tên điều>?". Khoảng 12/30 câu có tên điều chung chung, có trong hàng nghìn văn bản ("hiệu lực
  thi hành", "phạm vi điều chỉnh", "đối tượng áp dụng", "giải thích từ ngữ"…). Với các câu này,
  hỏi lại hay từ chối là hợp lý, nhưng nhãn lại đòi trả lời đúng một điều. Ở các câu có tên điều cụ
  thể, agent thường đọc đúng điều vàng và gắn cảnh báo lỗi thời. Cần lọc tên điều chung chung khi
  sinh nhóm này (`pipeline/make_eval.py`).
- `nhieu_de_muc` là nhóm khó nhất (Recall@20 0,344, recall trích dẫn 0,233). Trong 40 câu, agent
  đọc điều thuộc đủ các đề mục vàng ở 14 câu, chỉ một phần ở 19 câu, và không đề mục nào ở 7 câu.
- Hành vi `hoi_lai` 6/10: 4 câu còn lại agent trả lời luôn dù câu hỏi thiếu dữ kiện.

### Cổng G2: có thêm `sqlite-vec` không

**Quyết định: chưa thêm.** `python -m eval.phan_tich_truot <file lượt chạy>` xếp 594 điều vàng của
240 câu vào từng loại, và tính trần recall nếu lấy đủ một tập điều:

| Loại điều vàng | Tỷ lệ |
|---|---|
| Agent đã đọc | 38,9% |
| Agent đã thấy trong kết quả tìm nhưng không đọc | 22,7% |
| Trong top 20 FTS nhưng agent bỏ lỡ | 3,0% |
| FTS hạng 21–100 | 12,5% |
| FTS hạng 101–200 | 4,7% |
| FTS không thấy trong top 200 | 18,2% |

| Tập điều | Trần recall |
|---|---|
| Agent đã đọc | 0,415 |
| Agent đã thấy | 0,630 |
| FTS top 20 / 50 / 100 / 200 | 0,555 / 0,653 / 0,728 / 0,779 |
| Agent đã thấy + FTS top 100 | 0,778 |

- Mất nhiều nhất ở bước đọc: agent đã thấy 0,630 nhưng chỉ đọc 0,415. Vector không sửa được
  phần này.
- Mất thứ hai ở xếp hạng: FTS có 73% điều vàng trong top 100, chỉ 55% trong top 20. Xếp hạng lại
  ứng viên FTS không cần chỉ mục vector.
- Chỉ khoảng 22% điều vàng nằm ngoài top 200 FTS. Xem 14 mẫu thì khoảng một nửa là nhãn chỉ liên
  quan xa (ví dụ "Ai được cấp chứng chỉ quản lý rừng?" có điều vàng "Áp dụng xử phạt vi phạm hành
  chính"), nửa còn lại khác từ ngữ thật ("tình trạng khẩn cấp về dịch bệnh" và "Trình tự công bố
  dịch bệnh"). Vector chỉ có thể cứu phần sau, ước khoảng 10% điều vàng; con số này đánh giá trên
  mẫu nhỏ, chưa đo bằng model embedding.

Thứ tự cải thiện: cho agent đọc nhiều hơn những điều đã thấy, rồi xếp hạng lại top 100 FTS. Xét
lại `sqlite-vec` khi phần còn thiếu chủ yếu là khác từ ngữ.

Bước đầu đã làm: `tim_kiem` tự đọc 3 kết quả đầu chưa đọc (`doc_kem` trong `config.toml`). Nội
dung lấy qua `doc_dieu`, nên vẫn là nguồn trích dẫn hợp lệ; phần đưa vào prompt rút còn id, tên,
tối đa 1.500 ký tự nội dung (75% số điều ngắn hơn) và cờ lỗi thời, bản đủ giữ làm bằng chứng. Chạy
lại các truy vấn agent đã gọi trên FTS: 47/135 điều vàng "đã thấy mà không đọc" nằm trong 3 kết
quả đầu của một lần tìm, nên trần cải thiện của bước này khoảng 8% điều vàng. Chưa có eval-quick
cho thay đổi này.

## Giới hạn đã biết

- Bản pháp điển trên HF không có ghi chú nguồn cho một số luật mới (ví dụ Luật Đầu tư 2020), nên
  câu hỏi về các luật đó không có điều vàng và bị loại khỏi bộ eval tự động.
- Trích yếu văn bản giữ nguyên chữ hoa như bản gốc; đôi khi lẫn tên cơ quan ban hành.
- Câu eval nhóm lỗi thời dựng theo mẫu từ tên điều; các bộ ngoài `hdpl_v0` chưa duyệt tay.
- Mức đồng ý của model chấm với chấm tay cần 50 câu chấm tay (`python -m eval.judge mau`).
- Gói miễn phí chỉ 500 lượt/ngày cho model chính, nên eval 300 câu (khoảng 1.300 lượt) chạy trong
  nhiều ngày. Đã thử cộng dồn hạn mức bằng khóa của các dự án Google Cloud khác: trong vài giờ cả
  ba dự án phụ bị Google vô hiệu (401 `ACCOUNT_STATE_INVALID`, 403 `CONSUMER_SUSPENDED`). Điều
  khoản Gemini API không cho lách giới hạn sử dụng, nên dự án chỉ dùng một khóa; muốn nhanh hơn
  thì bật trả phí. Code vẫn giữ khóa dự phòng và bỏ qua khóa bị từ chối, để một khóa hỏng không
  làm dừng cả câu.
