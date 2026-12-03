# Báo cáo kỹ thuật ngắn

## Bài toán

Trả lời câu hỏi pháp luật tiếng Việt với trích dẫn tới từng Điều. Không crawl, không vector DB, chi
phí 0 đ: LLM dùng gói miễn phí của Gemini với một khóa.

- **Giai đoạn 1:** chạy trên một laptop (RTX 4060 8 GB).
- **Giai đoạn 2:** mở công khai từ một máy ở nhà, chỉ bật khi demo, qua Tailscale Funnel, kèm
  Postgres cho dữ liệu người dùng và vòng phản hồi về bộ eval.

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

- **Lưu trữ theo việc:** SQLite cho dữ liệu pháp luật (`legal.db`, mở chỉ đọc với `immutable=1`)
  và dữ liệu vận hành (`logs.db`: đếm lượt và cache LLM). Postgres chỉ cho dữ liệu người dùng tạo
  ra (phiên, câu hỏi, các bước, phản hồi), có hạn lưu 90 ngày; không có Postgres thì cùng schema
  nằm trong `data/user.db`. Không vector DB: vector `bge-m3` nằm trong `legal.db`.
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
  tới hết phiên. Chỉ dùng một khóa (`GEMINI_API_KEY`), mỗi model đếm lượt riêng. Chuyển model
  giữa một câu thì không gửi lại `thoughtSignature` cũ
  (chữ ký gắn với từng model) mà dùng chữ ký giả Gemini chấp nhận. Eval không dùng dự phòng, để mỗi
  báo cáo chỉ có một model. Không dùng bí danh (`gemini-flash-latest`) vì model đằng sau có thể đổi,
  làm số liệu eval không lặp lại được.
- **Tóm tắt nút** (`pipeline/summarize_nodes.py`): Qwen2.5 7B trên GPU tóm tắt đề mục và chương từ
  tên các mục con; chỉ để điều hướng khi duyệt cây, không làm căn cứ.

## Eval

300 câu, 6 nhóm (xem README). Cả 300 câu đã duyệt bằng mô hình ngôn ngữ, chủ dự án kiểm lại toàn
bộ, giữ 214 (xem
`eval/datasets/DUYET.md`); số liệu dưới đây đo trên cả 300 câu. Baseline chỉ FTS (240 câu có
điều vàng):

| Nhóm | Recall@5 | Recall@20 | MRR |
|---|---|---|---|
| tổng | 0,399 | 0,554 | 0,530 |
| don_gian | 0,383 | 0,541 | 0,576 |
| doi_thuong | 0,432 | 0,622 | 0,453 |
| nhieu_de_muc | 0,279 | 0,377 | 0,487 |
| loi_thoi | 0,567 | 0,733 | 0,528 |

Agent trên 60 câu rút gọn (`make eval-quick`). Model chấm ý chính là Qwen2.5 7B chạy local,
nên điểm ý chính chỉ để so giữa các lượt (xem mục "Model chấm ý chính" bên dưới):

| Chỉ số | Qwen 7B, trước gợi ý | Qwen 7B, sau gợi ý | Gemini, prompt v1 | Gemini, prompt v2 | Gemini, v2 + đọc kèm + xếp lại |
|---|---|---|---|---|---|
| Recall@20 (điều agent đã thấy) | 0,210 | 0,412 | 0,535 | 0,596 | 0,637 |
| MRR | 0,189 | 0,402 | 0,489 | 0,513 | 0,628 |
| Precision trích dẫn | 0,473 | 0,502 | 0,712 | 0,647 | 0,629 |
| Recall trích dẫn | – | 0,102 | 0,340 | 0,458 | 0,441 |
| Hành vi đúng (trả lời / hỏi lại / từ chối) | 0,717 | 0,733 | 0,867 | 0,950 | 0,933 |
| Ý chính đúng (model chấm) | 0,213 | 0,330 | 0,545 | 0,583 | 0,643 |
| Cảnh báo lỗi thời đúng | – | 0,50 | 0,67 | 0,83 | 0,83 |
| p50 / p95 | 7,2 s / 52 s | 8,6 s / 23 s | 4,9 s / 98 s (*) | 5,4 s / 12,9 s (*) | 4,4 s / 9,3 s (*) |
| Số bước trung bình | – | 1,2 | 2,5 | 3,2 | 2,4 |

"Gợi ý" là phản hồi khi trích dẫn sai: nếu model trả lời mà chưa đọc điều nào, phản hồi chỉ rõ các
id đã tìm thấy cần đọc bằng `doc_dieu` (hoặc nhắc gọi `tim_kiem` khi chưa tra gì). Model 7B
thường trả lời ngay không tra cứu, không bao giờ gọi `hoi_lai` (0/6 câu).

Gemini Flash-Lite (model mặc định) tốt hơn ở mọi chỉ số chất lượng: hỏi lại đúng 2/6 câu, từ chối
đúng 4/6, gọi tìm web 3 lần, chưa gọi `chuyen_gia` lần nào. Nhóm yếu nhất là `doi_thuong` (câu
người dân tự viết, precision trích dẫn 0,571). Ở truy xuất, agent vẫn kém FTS đơn thuần một chút
(Recall@20 0,535 so với 0,585 trên 48 câu có điều vàng của cùng bộ), vì chỉ tra trung bình 2,5 bước.

Prompt `he_thong_v2` (baseline tới khi có đọc kèm và xếp lại) cộng với kết quả `tim_kiem` gọn hơn (bỏ đoạn trích từ kết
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

`eval/reports/2026-11-29-c4c94f6-agent.json`, Gemini 3.5 Flash-Lite, prompt `he_thong_v2`. Chốt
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

### Cổng G2: truy xuất theo nghĩa

**Quyết định: xếp lại top 100 FTS theo nghĩa bằng vector `bge-m3` lưu trong `legal.db`; chưa dùng
`sqlite-vec`.** Đi qua ba bước.

**1. Điều vàng mất ở đâu.** `python -m eval.phan_tich_truot <file lượt chạy>` xếp 594 điều vàng
của 240 câu (lượt eval 256 câu) vào từng loại, không gọi LLM:

| Loại điều vàng | Tỷ lệ |
|---|---|
| Agent đã đọc | 38,9% |
| Agent đã thấy trong kết quả tìm nhưng không đọc | 22,7% |
| Trong top 20 FTS nhưng agent bỏ lỡ | 3,0% |
| FTS hạng 21–100 | 12,5% |
| FTS hạng 101–200 | 4,7% |
| FTS không thấy trong top 200 | 18,2% |

Trần recall: agent đọc 0,415, agent thấy 0,630, FTS top 20/100/200 là 0,555/0,728/0,779. Mất nhiều
nhất ở bước đọc và ở xếp hạng FTS. Lúc đầu, xem 14 mẫu điều ngoài top 200, ước vector chỉ cứu
được khoảng 10% điều vàng; bước 3 cho thấy ước lượng này quá thấp.

**2. Xếp lại bằng từ vựng không có ích.** Bộ dev 300 câu sinh từ hdpl, không trùng bộ eval
(`eval/dev/hdpl_dev_v1.jsonl`, `make_eval --loai-tru`). Xếp lại top 100–200 FTS theo tỷ lệ cụm từ
của câu hỏi có trong tên, nội dung, đường dẫn đề mục (dò 3.000 bộ trọng số trên dev): dev R@20
0,515 → 0,538, nhưng bộ eval chỉ 0,555 → 0,556. FTS đã dùng gần hết tín hiệu từ vựng.

**3. Theo nghĩa (bge-m3 qua Ollama, chạy trên RTX 4060):**

| Cách (bộ eval 240 câu) | R@5 | R@20 | MRR | R@100 |
|---|---|---|---|---|
| FTS | 0,399 | 0,555 | 0,530 | 0,728 |
| Vector thuần trên cả kho | 0,452 | 0,616 | 0,612 | 0,765 |
| Xếp lại top 100 FTS theo nghĩa | 0,460 | 0,621 | 0,611 | 0,728 |
| Ghép FTS và vector (RRF) | 0,462 | 0,615 | 0,608 | 0,809 |

Bộ dev cùng chiều (R@20 0,515 → 0,566 khi xếp lại top 100). Trong 132 điều vàng của bộ eval nằm
ngoài top 200 FTS, vector thuần thấy 21 điều trong top 20. Ghép với `sqlite-vec` chỉ tăng R@100,
không tăng R@20, mà phải thêm thư viện và chỉ mục, nên chọn xếp lại top 100 FTS.

Cách làm (`engine/vectors.py`, `pipeline/embed_nodes.py`):

- `make embed` embedding tên + 1.000 ký tự đầu nội dung của 65.967 điều (14 phút trên GPU lần
  đầu). Bộ đệm `data/embeddings.db` giữ vector theo mã băm văn bản: `make build` tự nạp lại, chỉ
  điều đổi nội dung mới phải embedding.
- Bảng `vec_dieu` trong `legal.db` giữ vector int8 kèm hệ số (1.028 byte): ba vector một trang 4 KB
  của SQLite, thêm 87 MB. Float16 (2.048 byte) chỉ vừa một vector một trang, thêm 268 MB. Lượng tử
  int8 làm R@20 giảm 0,004 (0,621 → 0,617).
- `tim_kiem` lấy 100 kết quả FTS, embedding câu tìm, xếp theo cosine bằng Python thuần, giữ 20.
  Thêm khoảng 90 ms mỗi lần tìm khi model đã nạp (`keep_alive` 30 phút; nạp lại mất khoảng 1,5 s).
  Ollama không chạy, sai model hoặc `legal.db` không có vector thì dùng thứ tự FTS như cũ.
- Đo lại bằng code dự án (`python -m eval.run_eval --che-do fts --xep-lai`): bộ eval R@5 0,460,
  R@20 0,617, MRR 0,610; bộ dev R@20 0,562. Chỉ 161 câu đã giữ sau duyệt (`--chi-da-duyet`): FTS
  R@20 0,653, MRR 0,647; xếp lại R@20 0,712, MRR 0,744.

Không phải câu nào cũng tốt hơn: với "công ty nợ lương, người lao động đơn phương chấm dứt hợp
đồng", FTS xếp Điều 35 Bộ luật Lao động (quyền của người lao động) hạng 3, còn xếp lại đẩy lên các
điều "đơn phương chấm dứt" của lĩnh vực khác.

Cùng đợt: `tim_kiem` tự đọc 3 kết quả đầu chưa đọc (`doc_kem`). Nội dung lấy qua `doc_dieu`, nên
vẫn là nguồn trích dẫn hợp lệ; prompt nhận id, tên, tối đa 1.500 ký tự và cờ lỗi thời, bằng chứng
giữ bản đủ. 47/135 điều vàng "đã thấy mà không đọc" nằm trong 3 kết quả đầu của một lần tìm.

Eval-quick với cả hai thay đổi (commit 14cde89, cột cuối bảng agent ở trên; nay là baseline):

| Chỉ số | Prompt v2 | + đọc kèm, xếp lại |
|---|---|---|
| Recall@5 / Recall@20 / MRR | 0,389 / 0,596 / 0,513 | 0,483 / 0,637 / 0,628 |
| Precision / recall trích dẫn | 0,647 / 0,458 | 0,629 / 0,441 |
| Hành vi đúng | 0,950 | 0,933 |
| Ý chính đúng (Qwen chấm, 35 câu) | 0,583 | 0,643 |
| p95 không gồm chờ / gồm chờ | 12,9 s / 96 s | 9,3 s / 66 s |
| Số bước / lượt gọi LLM mỗi câu | 3,2 / 4,32 | 2,4 / 3,48 |

Tăng rõ nhất ở `nhieu_de_muc`: Recall@20 0,41 → 0,53, precision trích dẫn 0,50 → 0,73, ý chính
0,39 → 0,54. Giảm ở `doi_thuong`: precision trích dẫn 0,69 → 0,45 (8 câu, dao động lớn). Câu hỏng
hành vi (q0061, hỏi về Nghị quyết 24) trước được tính trả lời nhưng không có trích dẫn nào, nay từ
chối sau khi đọc 3 điều không liên quan; cả hai lần đều không tìm ra điều vàng. Lượt chạy đo hai
thay đổi cùng lúc, chưa tách đóng góp từng phần. Báo cáo và tên file lượt chạy nay ghi `doc_kem`
và `xep_lai` (model, top, số lần embedding lỗi).

### Prompt v3: câu trả lời dạng bảng (giai đoạn 3)

`he_thong_v3` thêm trường `bang` (so sánh từ 3 mục trở lên theo cùng tiêu chí, mỗi hàng có trích
dẫn và được kiểm bằng code như một ý). Lượt eval-quick đầu tiên với v3 tụt ý chính và p95 so với
baseline, nên chạy thêm một lượt v2 cùng điều kiện (không dùng cache lời gọi LLM, `--khong-cache`)
để tách ảnh hưởng của prompt khỏi thay đổi phía Gemini:

| Chỉ số | Baseline v2 (30/11) | v3 không cache (2/12) | v2 không cache (3/12) |
|---|---|---|---|
| Recall@20 | 0,637 | 0,629 | 0,594 |
| Precision trích dẫn | 0,629 | 0,659 | 0,620 |
| Hành vi đúng | 0,933 | 0,933 | 0,933 |
| Ý chính đúng (Qwen chấm) | 0,643 (35 câu) | 0,557 (35 câu) | 0,552 (32 câu) |
| p50 / p95 không gồm chờ | 4,4 s / 9,3 s | 5,4 s / 18,9 s | 12,0 s / 27,6 s |
| Lượt gọi LLM mỗi câu | 3,48 | 3,48 | 3,65 |

v2 chạy lại cũng tụt ý chính và p95 y như v3 (`eval.regress` báo tụt cả hai so với baseline). So v3
với lượt v2 cùng điều kiện thì đạt dung sai ở mọi chỉ số, v3 còn nhỉnh hơn ở Recall@20 và precision.
Chỗ tụt vì vậy đến từ phía Gemini (độ trễ và cách trả lời thay đổi giữa các ngày), không phải từ
prompt. Bật v3 làm mặc định. Hai lượt cách nhau một ngày, chưa phải cùng ngày đúng nghĩa; dao động
giữa hai ngày liền nhau ở đây nhỏ hơn nhiều so với khoảng cách tới baseline.

Bộ `eval/bang/` (10 câu so sánh): 5/10 câu có bảng; trên eval-quick 1/60 câu có bảng khi không cần
(`eval/bang/README.md`).

Chế độ công khai (`config.public.toml`, bỏ `mo_van_ban_goc`), v3 không cache ngày 3/12
(`eval/reports/2026-12-03-17b7d91-v3-cong-khai-agent-quick.json`): Recall@20 0,622, precision
0,622, hành vi 0,917, ý chính 0,630 (32 câu), p95 33,0 s. So với lượt v2 không cache cùng ngày
(`…-v2-sach-agent-quick.json`) thì đạt mọi dung sai; so với lượt công khai ở A1 (1/12) chỉ tụt
p95 (9,7 s → 33,0 s), cùng mức chậm của lượt v2 chạy lại (27,6 s).

Độ trễ là vấn đề riêng cần theo dõi: p95 không gồm chờ hạn mức đã tăng gấp 3 so với cuối tháng 11
ở cả hai prompt. Baseline `eval/reports/baseline-agent-quick.json` (30/11) vì vậy đang làm mọi lượt
mới tụt p95; nên đo lại baseline khi độ trễ của Gemini ổn định lại.

### Thử nghiệm sau G2: tách từ và cross-encoder (giai đoạn 3)

Hai hướng cải thiện truy xuất, chỉ áp dụng nếu eval chứng minh tốt hơn: R@20 tăng vượt dung sai
trên cả bộ eval lẫn bộ dev, và độ trễ tìm trên CPU tăng dưới 1 s. Đo bằng FTS và xếp hạng, không
gọi LLM (`eval/thu_nghiem/`).

**Tách từ bằng pyvi** (`eval/thu_nghiem/tach_tu.py`, `eval/reports/thu-tach-tu.json`): dựng một
bảng FTS5 riêng trên văn bản đã tách từ ("lao_động" là một token, `tokenchars '_'`), câu hỏi tách
cùng cách, giữ bỏ cụm hỏi đáp, đồng nghĩa và trọng số bm25 như `build_query`.

| Bộ | R@20 FTS hiện tại → tách từ | R@20 sau xếp lại bge-m3 | R@100 |
|---|---|---|---|
| eval (240 câu) | 0,554 → 0,532 | 0,617 → 0,590 | 0,728 → 0,681 |
| dev (300 câu) | 0,515 → 0,463 | 0,562 → 0,534 | 0,686 → 0,634 |
| đã duyệt (161 câu) | 0,653 → 0,643 | 0,712 → 0,687 | 0,825 → 0,782 |

Kém hơn ở mọi bộ, nên không áp dụng. R@100 giảm khoảng 0,05 nên bước xếp lại bge-m3 cũng không bù
được. Truy vấn hiện tại đã ghép cụm hai âm tiết thành phrase, nên tách từ không thêm thông tin; nó
còn làm mất khớp một phần (một token "lao_động" không khớp văn bản chỉ có "lao") và chịu lỗi tách
của pyvi trên văn bản pháp luật. Vector sparse của bge-m3 không thử: Ollama chỉ trả vector dense,
và cả lần này lẫn lần xếp lại theo từ vựng ở G2 đều cho thấy thêm tín hiệu từ vựng khó giúp.

**Cross-encoder `bge-reranker-v2-m3`** (`eval/thu_nghiem/cross_encoder.py`,
`eval/reports/thu-cross-encoder.json`): bản ONNX int8 của `onnx-community/bge-reranker-v2-m3-ONNX`
(ghim revision), chạy bằng `onnxruntime` trên CPU 16 luồng, cắt 512 token mỗi cặp. Biến thể
`ce_bge_k`: FTS top 100, xếp lại theo bge-m3 như hiện nay, rồi cross-encoder xếp lại k kết quả đầu.
`ce_fts_30`: cross-encoder xếp lại thẳng 30 kết quả đầu của FTS, bỏ bge-m3.

| Bộ | Cách | R@5 | R@20 | MRR |
|---|---|---|---|---|
| eval (240 câu) | bge-m3 (hiện tại) | 0,460 | 0,617 | 0,611 |
| | + CE top 20 | 0,468 | 0,617 | 0,639 |
| | + CE top 30 | 0,471 | 0,620 | 0,643 |
| | FTS 30 → CE | 0,455 | 0,575 | 0,631 |
| dev (300 câu) | bge-m3 (hiện tại) | 0,398 | 0,562 | 0,614 |
| | + CE top 20 | 0,432 | 0,562 | 0,653 |
| | + CE top 30 | 0,425 | 0,575 | 0,655 |
| | FTS 30 → CE | 0,411 | 0,532 | 0,644 |
| đã duyệt (161 câu) | bge-m3 (hiện tại) | 0,558 | 0,712 | 0,744 |
| | + CE top 30 | 0,556 | 0,715 | 0,766 |

Độ trễ chấm (30 câu, không dùng đệm): top 20 p50 5,8 s, p95 6,3 s; top 30 p50 8,8 s, p95 9,8 s.
Top 50 cho kết quả không hơn top 30.

Không áp dụng:
- R@20 tăng nhiều nhất 0,013 (dev, top 30), dưới dung sai 0,05. Xếp lại đúng top 20 thì R@20
  không đổi được, vì tập 20 điều giữ nguyên.
- Cross-encoder đẩy điều đúng lên đầu tốt hơn: MRR tăng 0,02–0,04, R@5 tăng tới 0,034 trên dev.
  Nhưng mức tăng vẫn dưới hoặc chỉ ngang dung sai, và chưa rõ có thành câu trả lời tốt hơn: agent
  đọc kèm 3 kết quả đầu (`doc_kem`) rồi tự tìm thêm.
- Mỗi lần `tim_kiem` chậm thêm 6–10 s trên máy chủ chỉ có CPU, gấp nhiều lần ngưỡng 1 s; một câu
  hỏi thường gọi `tim_kiem` 2–3 lần.
- Bỏ bge-m3 và chỉ dùng cross-encoder (`FTS 30 → CE`) còn kém hơn cách hiện tại về R@20, vì bge-m3
  xếp lại trên 100 kết quả nên kéo được điều đúng từ hạng 30–100 lên.
- Có thể đo lại trên laptop có GPU (chưa đo ở lần này). Nếu độ trễ dưới 1 s thì thử bật cho riêng
  máy đó, kèm `make eval-quick` để xem MRR cao hơn có làm tăng ý chính không.

## Model chấm ý chính và dung sai hồi quy

50 câu lấy từ lượt eval đầy đủ (prompt v2), chia đều ba nhóm có ý chính (17 `don_gian`, 17
`doi_thuong`, 16 `nhieu_de_muc`; `python -m eval.judge mau`, thứ tự theo mã băm id nên cố định).
Mỗi câu được chấm tham chiếu theo từng ý (đạt nếu nêu đúng nghĩa; sai mức, sai thời hạn, sai chủ
thể là không đạt) bằng một model lớn hơn Qwen, ghi trong `eval/cham/cham_50.jsonl` kèm ghi chú cho
các ca khó. Chủ dự án đã kiểm lại cả 50 câu và đồng ý với mọi điểm; cột `duyet` ghi điều đó
(`eval.judge dong-y --chi-da-duyet` chỉ tính các câu đã duyệt, kết quả như bảng dưới).

| `python -m eval.judge dong-y` | Kết quả |
|---|---|
| Câu so được (Qwen trả đúng dạng) | 45/50 |
| Ý chấm giống nhau | 81% (119 ý) |
| Câu lệch không quá 0,25 | 71% |
| Lệch điểm trung bình | 0,12 |
| Điểm trung bình: đối chiếu / Qwen | 0,41 / 0,52 |

Qwen thường cho đạt khi câu trả lời nói chung chung đúng hướng mà thiếu con số (mức phạt, thời
hạn). Điểm ý chính của Qwen vì vậy cao hơn thực tế và chỉ dùng để so tương đối giữa các lượt;
đổi model chấm (`[llm] cham_provider`) tốn thêm lượt gọi trên gói miễn phí.

Dung sai của `eval.regress` (`config.toml` `[eval.dung_sai]`) chốt theo độ lệch chuẩn bootstrap
(1.000 lần lấy mẫu lại 60 câu của baseline): recall@5, recall@20, MRR, precision và recall trích
dẫn 0,05–0,065, ý chính 0,05, hành vi đúng 0,03. Dung sai lấy xấp xỉ một độ lệch chuẩn: 0,05 cho
các chỉ số trên, 0,035 cho hành vi đúng (cho phép đổi 2/60 câu, chặn từ 3 câu), p95 25%. So theo
nhóm thì dung sai nhân sqrt(số câu tổng / số câu nhóm), vì nhóm nhỏ dao động mạnh hơn.

## Demo

10 câu trong `eval/demo/cau_demo.json`, mỗi câu một hành vi (đơn giản, đời thường, nhiều đề mục,
lỗi thời, câu nối tiếp, hỏi lại, từ chối); kịch bản trong [demo.md](demo.md). `make demo` chạy
cả 10 câu qua `/api/chat` (luồng SSE của giao diện), nghỉ 20 giây giữa các câu: 10/10 đúng hành
vi, p50 3,2 s, p95 4,1 s, không câu nào chờ giới hạn lượt. Hai lần chạy thử trước đó p95 khoảng
6,6–6,8 s; một câu (d04) có 1/5 lần bị bỏ ý ở bước kiểm tra trích dẫn.

## Bản công khai và dữ liệu người dùng (giai đoạn 2)

**Đưa ra Internet.** Dùng Tailscale Funnel (URL cố định `*.ts.net`), không cần VPS, tên miền hay mở
cổng router. Không dùng Cloudflare quick tunnel vì không hỗ trợ SSE.
- **IP người gọi:** tài liệu Tailscale không ghi Funnel gắn header gì, nên đọc mã nguồn tailscaled
  (`ipn/ipnlocal/serve.go`). Funnel proxy tới `127.0.0.1`, ghi đè `X-Forwarded-For` bằng IP người
  gọi, và đặt `Tailscale-Funnel-Request: ?1` sau khi xóa mọi bản do client tự gửi.
- **Chỉ tin header khi kết nối đến từ proxy tin cậy.** Trong Docker, kết nối vào container đi từ
  gateway của mạng compose, và địa chỉ này khác nhau giữa các máy. Mạng compose vì vậy được ghim
  subnet `172.30.77.0/24`, gateway nằm trong `proxy_tin_cay`; `/quan-tri` hiện địa chỉ kết nối để
  kiểm khi triển khai.
- **Thử trong Docker** với `X-Forwarded-For` giả lập: hai IP được đếm riêng. SSE vẫn hiện dần, sự
  kiện đầu tới sau 1,2 s.
- **Phòng khi SSE bị đệm:** giao diện chuyển sang `?stream=0` (một JSON khi xong) cho các câu sau.
  Câu đang hỏi không gửi lại, vì gửi lại tốn thêm lượt.

**Chống lạm dụng** (`config.public.toml`, gộp lên `config.toml`):
- Giới hạn lượt: 3 câu mỗi phút và 20 câu mỗi ngày cho mỗi IP, giới hạn theo phiên, 10 phản hồi
  mỗi phút.
- Ngừng nhận câu mới khi lượt Gemini còn lại trong ngày (model chính cộng dự phòng) dưới 40.
- Turnstile tùy chọn ở câu đầu mỗi phiên.
- Mọi kiểm tra chạy trước khi trừ lượt, nên câu bị từ chối không tốn lượt nào.
- Eval-quick với cấu hình công khai (thiếu tool `mo_van_ban_goc`, không có dự phòng Ollama) đạt
  so với baseline: Recall@20 0,602 (baseline 0,637, dung sai 0,05), precision trích dẫn 0,650,
  hành vi đúng 0,950, ý chính 0,672, p95 9,7 s.

**Quyền riêng tư và bản quyền:**
- Không lưu IP thô: chỉ lưu HMAC với muối ngẫu nhiên trong RAM, muối đổi mỗi ngày, nên không nối
  được giữa các ngày.
- Câu hỏi, các bước và phản hồi bị xóa sau 90 ngày, lúc server khởi động và mỗi 6 giờ.
- Hộp thông báo ở lần đầu mở trang nói rõ câu hỏi được gửi tới Gemini gói miễn phí.
- Người dùng xin xóa qua issue GitHub; quản trị viên tìm câu hỏi theo ngày và vài chữ rồi xóa.
- Toàn văn thuvienphapluat.vn không hiển thị khi công khai: API trả 403, tool `mo_van_ban_goc` bị
  tắt, bước `doc_van_ban` gửi xuống giao diện không kèm đoạn văn.

**Postgres chỉ cho dữ liệu người dùng.**
- `engine/userstore.py` có hai bản cài đặt cùng hành vi, chạy chung một bộ test hợp đồng:
  - Postgres: psycopg 3, connection pool, SQL viết tay.
  - SQLite (`data/user.db`), để chạy local và test không cần Docker.
- Schema đổi bằng file migration có SHA-256. Server không mở Postgres còn migration chưa áp dụng.
- Dữ liệu cũ trong `logs.db` chép sang bằng một script chạy lại không tạo bản trùng.
- CI có service Postgres, nên phần test Postgres chạy thật.

**Vòng phản hồi:**
- 👍/👎 kèm lý do, nút "trích dẫn này không đúng". Mỗi phiên một phản hồi cho mỗi câu hỏi, gửi lại
  thì cập nhật.
- `/quan-tri` trả 404 cho mọi request mang header Funnel. Cách chặn theo header vẫn đúng ngay cả
  khi `proxy_tin_cay` cấu hình sai. Form POST phải đến từ chính trang quản trị.
- `make phan-hoi-eval` xuất phản hồi báo sai đã xem thành ứng viên với `"duyet": null`. Ứng viên
  không bao giờ tự vào `eval/datasets/`: người duyệt phải ẩn danh câu hỏi và điền điều vàng trước.

## Giới hạn đã biết

- Bản pháp điển trên HF không có ghi chú nguồn cho một số luật mới (ví dụ Luật Đầu tư 2020), nên
  câu hỏi về các luật đó không có điều vàng và bị loại khỏi bộ eval tự động.
- Trích yếu văn bản giữ nguyên chữ hoa như bản gốc; đôi khi lẫn tên cơ quan ban hành.
- Câu eval nhóm lỗi thời dựng theo mẫu từ tên điều. Điều vàng lấy từ hdpl có thể thiếu, kể cả sau
  khi đã duyệt và kiểm lại.
- Điểm ý chính của Qwen cao hơn bộ 50 câu đối chiếu khoảng 0,1, nên chỉ dùng để so giữa các lượt.
- Gói miễn phí chỉ 500 lượt/ngày cho model chính, nên eval 300 câu (khoảng 1.300 lượt) chạy trong
  nhiều ngày. Đã thử cộng dồn hạn mức bằng khóa của các dự án Google Cloud khác: trong vài giờ cả
  ba dự án phụ bị Google vô hiệu (401 `ACCOUNT_STATE_INVALID`, 403 `CONSUMER_SUSPENDED`). Điều
  khoản Gemini API không cho lách giới hạn sử dụng, nên dự án chỉ dùng một khóa; muốn nhanh hơn
  thì bật trả phí. Code đã gỡ phần đọc khóa phụ; khóa bị từ chối thì chuyển sang model dự phòng,
  để một khóa hỏng không làm dừng cả câu.
- Bộ đếm lượt theo IP và theo phiên nằm trong RAM (một tiến trình): khởi động lại server thì đếm
  lại từ đầu. Ngân sách Gemini cả ngày thì không bị ảnh hưởng, vì đếm trong `logs.db`.
- Mỗi hội thoại có mã phiên riêng lưu trong `localStorage`: giữ mã là đủ quyền gửi phản hồi và xóa
  hội thoại trên máy chủ. Xóa dữ liệu trang web thì mất mã, khi đó chỉ còn cách xin xóa qua issue
  (hoặc chờ hạn lưu 90 ngày). Hội thoại tạo trước khi có mã riêng chỉ xóa được trên trình duyệt.
- Bản công khai chỉ chạy khi máy ở nhà bật. Tìm câu hỏi ở `/quan-tri` trên SQLite chỉ không phân
  biệt hoa thường với chữ ASCII; Postgres dùng `ILIKE` nên không bị.
