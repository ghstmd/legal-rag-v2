# Legal RAG v2

Trợ lý hỏi đáp pháp luật tiếng Việt. Một agent tự chọn công cụ để tra Bộ pháp điển và toàn văn
văn bản gốc, rồi trả lời kèm trích dẫn tới từng Điều. Trích dẫn được kiểm tra bằng code: chỉ điều
agent đã thực sự đọc trong phiên mới được trích. Điều có thể đã bị văn bản mới hơn thay thế, bãi bỏ
hoặc sửa đổi được gắn cảnh báo.

Chạy trên localhost, hoặc mở công khai từ một máy ở nhà qua Tailscale Funnel với chi phí 0 đ. Bản
công khai có giới hạn lượt theo IP, thông báo quyền riêng tư, hạn lưu 90 ngày. Người dùng gửi phản
hồi 👍/👎, quản trị viên phân loại ở `/quan-tri` và xuất thành ứng viên cho bộ eval.

Bản demo cho CV. Nội dung do AI tạo, không phải tư vấn pháp lý.

![Kiến trúc](docs/kien_truc.svg)

## Chạy nhanh

Cần [uv](https://docs.astral.sh/uv/) (tự tải Python 3.12), Node 22+ để build giao diện, và một
khóa Gemini miễn phí ([Google AI Studio](https://aistudio.google.com/)). Ollama là tùy chọn: có
thì `tim_kiem` xếp lại kết quả theo nghĩa bằng `bge-m3`, không có thì chỉ dùng FTS.

```bash
make setup                 # uv sync, build giao diện vào web/dist
cp .env.example .env       # điền GEMINI_API_KEY
make ingest build          # tải dữ liệu HF (~2,4 GB) và dựng data/legal.db (~3 phút)
ollama pull bge-m3 && make embed   # tùy chọn: vector điều (~14 phút trên GPU lần đầu)
make serve                 # http://localhost:8000
```

Hoặc bằng Docker (dựng `legal.db` ở lần chạy đầu, dùng `data/summaries.jsonl` có sẵn nên không
cần GPU). Container dùng chung thư mục `data/` với máy. Mặc định không có Ollama nên `tim_kiem` chỉ
dùng FTS; muốn xếp lại theo nghĩa thì chạy `make embed` trên máy rồi bật Ollama trong compose.
Compose kèm Postgres cho dữ liệu người dùng (xem mục bên dưới), app tự áp dụng migration khi khởi
động:

```bash
cp .env.example .env       # điền GEMINI_API_KEY và PG_PASSWORD
docker compose up
# tùy chọn: Ollama trong compose để xếp lại theo nghĩa
docker compose --profile ollama up -d && docker compose exec ollama ollama pull bge-m3          # GPU NVIDIA
docker compose --profile ollama-cpu up -d && docker compose exec ollama-cpu ollama pull bge-m3  # chỉ CPU
```

`/health` cho biết `xep_lai_theo_nghia`: `tat`, `chua_dung` (chưa tìm lần nào), `ok`, hoặc `loi`
(Ollama không trả lời, đang dùng thứ tự FTS và thử lại sau 60 giây).

Hỏi thử ở terminal: `uv run python -m agent.cli ask "Lao động nữ được nghỉ thai sản bao lâu?"`.
Thêm `--provider ollama` để chạy hoàn toàn local.

## Lệnh

| Lệnh | Việc |
|---|---|
| `make setup` | Cài Python và frontend |
| `make test` | ruff và pytest, chỉ dùng `tests/fixtures`, không gọi mạng |
| `make ingest` | Tải parquet HF theo đúng revision ghim trong `config.toml` |
| `make build` | Dựng `data/legal.db` và `eval/reports/build-<ngày>.json` |
| `make summarize` | Tóm tắt đề mục và chương bằng Ollama (GPU), ghi tiếp được |
| `make embed` | Vector `bge-m3` cho mọi điều vào `legal.db` (Ollama, GPU), có bộ đệm |
| `make eval-data` | Sinh câu eval từ hdpl |
| `make eval-fts` | Eval chỉ truy xuất FTS, không tốn lượt LLM |
| `make eval-quick` | Eval agent 60 câu (trước mỗi lần merge) |
| `make eval` | Eval agent 300 câu, theo lô 60 câu, chạy lại để làm tiếp |
| `make serve` | API và giao diện ở cổng 8000 |
| `make demo` | 10 câu demo qua API đang chạy: kiểm tra hành vi, đo p50/p95 ([kịch bản](docs/demo.md)) |
| `make pg` | Bật Postgres cho dữ liệu người dùng bằng Docker (cần `PG_PASSWORD` trong `.env`) |
| `make migrate` | Áp dụng `db/migrations` vào Postgres ở `USER_DB_URL` |
| `make don-du-lieu` | Xóa câu hỏi quá hạn lưu (`[user_db] han_luu_ngay`, 90 ngày) |
| `make phan-hoi-eval` | Xuất phản hồi báo sai đã xem thành ứng viên eval (`eval/cache/`, chưa duyệt) |
| `make public` | Bản công khai trong Docker: app, Postgres, Ollama CPU ([triển khai](docs/trien_khai.md)) |
| `make funnel` / `make funnel-tat` | Bật hoặc tắt Tailscale Funnel tới cổng 8000 |
| `make tunnel` | Link tạm qua Cloudflare quick tunnel (đặt `API_USER`, `API_PASS` trước); chỉ để thử, không có SSE |

## Chế độ công khai

Đưa lên Internet bằng Tailscale Funnel, chi phí 0 đ: `make public` rồi `make funnel` (cách cài và
kiểm tra trên Linux và Windows ở [docs/trien_khai.md](docs/trien_khai.md)).

`CONFIG=config.public.toml make serve` bật các giới hạn cần khi cho người lạ dùng. File này chỉ
chứa phần khác và được gộp lên `config.toml` (cũng dùng được với `--config` của các lệnh eval).

- **Giới hạn lượt** (`[public]`): 3 câu mỗi phút và 20 câu mỗi ngày cho mỗi IP, giới hạn theo phiên
  (`session_max_questions`), và ngừng nhận câu mới khi lượt Gemini còn lại trong ngày (model chính
  cộng dự phòng) dưới `du_tru`. Câu bị từ chối trả 429 kèm mã (`qua_nhanh`, `het_luot_ngay_ip`,
  `het_luot_phien`, `het_luot_ngay`) và thông báo tiếng Việt; ngày tính theo hạn mức Gemini, làm mới
  lúc 15:00 giờ Việt Nam.
- **IP thật** sau Tailscale Funnel: chỉ tin `X-Forwarded-For` khi kết nối tới từ `proxy_tin_cay`.
  - Funnel proxy tới 127.0.0.1 và ghi đè header này; hành vi này đọc từ mã nguồn tailscaled, vì tài
    liệu không ghi.
  - Trong Docker, kết nối đi vào từ gateway cố định 172.30.77.1 của mạng compose.
  - Bộ đếm chỉ giữ IP đã băm với muối đổi mỗi ngày, trong RAM.
- **Ẩn và chặn:** không có `/docs`, `/redoc`, `/openapi.json`; toàn văn văn bản gốc
  (`/api/van-ban/{id}/toan-van`) trả 403 vì thuộc bản quyền thuvienphapluat.vn; khung bên chỉ hiện
  metadata kèm liên kết bản gốc; tool `mo_van_ban_goc` bị tắt (`[agent] tat_tool`). Agent vẫn đọc được
  văn bản gốc bằng `doc_van_ban`. Model dự phòng chỉ còn `gemini-3.1-flash-lite` (máy chủ chỉ có CPU).
- **Eval-quick với cấu hình này** đạt so với baseline: Recall@20 0,602, precision trích dẫn 0,650,
  hành vi đúng 0,950, ý chính 0,672, p95 9,7 s (`eval/reports/2026-12-01-204206d-agent-quick.json`).
- **SSE bị đệm:** nếu 10 giây chưa có sự kiện đầu, giao diện hỏi các câu sau bằng
  `/api/chat?stream=0` (một JSON khi xong).
- **Turnstile** của Cloudflare (tùy chọn): đặt `TURNSTILE_SITE_KEY`, `TURNSTILE_SECRET` trong `.env`
  thì câu đầu của mỗi phiên phải qua xác minh.
- **Quyền riêng tư:** lần đầu mở trang có hộp thông báo rằng câu hỏi được gửi tới Google Gemini gói
  miễn phí; trang `/quyen-rieng-tu` nói rõ lưu gì, lưu bao lâu và cách xin xóa.

## Dữ liệu người dùng

Câu hỏi, các bước tool, câu trả lời và phản hồi nằm trong Postgres khi `.env` có `USER_DB_URL`,
không thì trong `data/user.db` (SQLite, cùng hành vi) để chạy local không cần Docker. `logs.db` chỉ
còn đếm lượt gọi LLM và cache. Dữ liệu pháp luật không bao giờ vào Postgres.

```bash
# .env: PG_PASSWORD=<mật khẩu>, USER_DB_URL=postgresql://legal:<mật khẩu>@127.0.0.1:5433/legal_rag
make pg migrate                       # Postgres 17 trong Docker, chỉ mở cổng trên 127.0.0.1
uv run python -m db.import_logs       # chép một lần queries/steps/feedback cũ từ logs.db
uv run python -m db.import_logs --xoa-cu   # chạy lại được, không tạo bản trùng; xong thì xóa bảng cũ
```

- **Schema:** `db/migrations/NNNN_*.sql`, áp dụng bằng `db/migrate.py` theo thứ tự, ghi vào
  `schema_migrations` kèm SHA-256. File đã áp dụng mà bị sửa thì dừng: đổi schema bằng file mới.
  Server không khởi động nếu Postgres còn migration chưa áp dụng.
- **Hạn lưu:** câu hỏi cũ hơn 90 ngày bị xóa cùng các bước và phản hồi, lúc server khởi động, mỗi 6
  giờ và khi chạy `make don-du-lieu`. Câu có phản hồi đã đưa vào eval thì giữ, nhưng xóa nội dung
  câu hỏi và tham số các bước. Phiên chỉ lưu IP đã băm với muối đổi mỗi ngày.
- **Test:** bộ test hợp đồng `tests/test_userstore.py` chạy cho cả hai bản cài đặt; phần Postgres
  chỉ chạy khi có `TEST_PG_URL` (CI có service Postgres).

### Phản hồi và trang quản trị

- **Dưới mỗi câu trả lời:** 👍 / 👎. Bấm 👎 mở form chọn lý do (trích dẫn sai, thiếu căn cứ, sai
  nội dung, luật đã thay đổi, không hiểu câu hỏi, khác) và ghi chú tối đa 2000 ký tự.
  - Mỗi phiên một phản hồi cho mỗi câu hỏi; gửi lại thì cập nhật bản cũ.
  - Mỗi hội thoại có mã phiên riêng (UUID lưu cùng lịch sử trong trình duyệt). Chỉ trình duyệt giữ mã
    đó mới gửi được phản hồi, kể cả từ tab khác.
- **Xóa hội thoại:** nút ✕ ở cột Lịch sử (hoặc "Xóa toàn bộ lịch sử") xóa hội thoại khỏi trình
  duyệt và xóa mọi câu hỏi, bước, phản hồi của phiên đó trên máy chủ (`POST /api/hoi-thoai/xoa`).
  Turnstile và `session_max_questions` tính theo từng hội thoại; giới hạn theo IP vẫn giữ.
  - Khi công khai, giới hạn 10 phản hồi mỗi phút cho mỗi IP.
- **Khung bên:** mở một điều từ trích dẫn thì có nút "Trích dẫn này không đúng".
- **Lượt còn lại:** dưới ô nhập có dòng "Còn 17/20 câu hôm nay · hội thoại này còn 28 câu · làm
  mới lúc 15:00 giờ Việt Nam" (`GET /api/luot`), cảnh báo khi hệ thống sắp hết lượt Gemini. Chạy
  local thì hiện số lượt Gemini còn lại.
- **`/quan-tri`:** cần `ADMIN_USER`, `ADMIN_PASS` trong `.env`. Đăng nhập bằng form
  (`/quan-tri/dang-nhap`): cookie phiên ký HMAC, HttpOnly, SameSite=Strict, hết hạn sau 8 giờ, tối đa
  5 lần thử mỗi phút; khởi động lại server thì đăng nhập lại.
  - Mọi request đi qua Tailscale Funnel nhận 404, nên chỉ mở được trên máy chủ hoặc trong tailnet.
  - Lọc phản hồi theo lý do và trạng thái; xem câu hỏi, câu trả lời, các bước; đổi trạng thái.
  - Thống kê 14 ngày: số câu mỗi ngày, tỷ lệ 👍, lý do hay gặp, lượt Gemini; lượt LLM, token vào/ra
    và p50/p95 thời gian trung bình mỗi câu; bảng lượt gọi và token theo ngày và model.
  - Tìm câu hỏi theo ngày và vài chữ, rồi xóa hẳn khi người hỏi xin xóa.
- **Từ phản hồi tới eval:** `make phan-hoi-eval` xuất phản hồi `da_xem` báo sai vào
  `eval/cache/ung_vien_tu_phan_hoi.jsonl` với `"duyet": null`.
  - Không bao giờ tự thêm vào `eval/datasets/`.
  - Người duyệt ẩn danh câu hỏi và điền điều vàng trước khi chép sang, rồi đổi phản hồi sang
    `dua_vao_eval`.

## Giao diện

- **Câu trả lời:** các ý kèm trích dẫn `[n]`, bảng khi so sánh từ 3 mục trở lên, chip "Căn cứ" (rê
  chuột để xem trước điều, bấm để mở nguyên văn ở khung bên), các bước tra cứu, nút Sao chép,
  👍/👎.
- **Lịch sử:** lưu trong trình duyệt, tìm không dấu, nhóm theo ngày, đổi tên, xóa (xóa cả trên máy
  chủ).
- **Khác:** sáng/tối theo máy hoặc chọn tay, phím tắt (`/` gõ câu hỏi, Ctrl+K hội thoại mới, Esc
  đóng khung bên), dòng lượt còn lại dưới ô nhập, giao diện điện thoại có khung bên dạng tấm trượt.

## Cách hoạt động

**Dữ liệu** (chỉ từ Hugging Face, ghim theo SHA):

| Khóa | Bộ HF | Dùng cho |
|---|---|---|
| `phapdien` | `tmquan/phapdien-moj-gov-vn` | Cây chủ đề > đề mục > chương > điều, ghi chú nguồn, ghi chú liên quan |
| `vbpl` | `tmquan/thuvienphapluat-vn-vbpl` | Toàn văn văn bản gốc và quan hệ giữa văn bản (nguồn thuvienphapluat.vn) |
| `hdpl` | `tmquan/thuvienphapluat-vn-hdpl` | Nguồn câu hỏi eval, không hiển thị |
| `pbgdpl` | `tmquan/pbgdpl-vn-legal-qna` | Eval phụ, không hiển thị |

`make build` dựng một file SQLite duy nhất (`data/legal.db`):

- **Cây:** 43 chủ đề, 202 đề mục, 2.881 chương (dựng từ `chapter_title`), 65.967 điều. Khóa điều
  là `record_id` vì `article_id` bị trùng.
- **Văn bản gốc:** 5.870 văn bản mà pháp điển nhắc tới, và các văn bản sửa đổi, thay thế, bãi bỏ
  chúng. 97,6% ghi chú nguồn nối được tới văn bản (khớp theo dòng "Số:" ở đầu toàn văn).
- **Cạnh:** `NGUON` (điều → văn bản), `LIEN_QUAN`, `SUA_DOI`, `THAY_THE`, `BAI_BO`, `HUONG_DAN`.
  Quan hệ giữa văn bản chỉ lấy từ chỗ có cấu trúc rõ: ghi chú nguồn của pháp điển, trích yếu mở
  đầu bằng động từ, điều khoản hiệu lực. Không đoán: còn mơ hồ thì ghi vào báo cáo build.
- **FTS5:** `fts_dieu` (giữ dấu), `fts_dieu_kd` (không dấu, đ → d), `fts_van_ban`.

**Agent** (`agent/`): model rẻ (mặc định Gemini Flash-Lite) tự quyết định trả lời luôn hay gọi
một trong 11 tool: `tim_kiem`, `duyet_cay`, `doc_dieu`, `lien_quan`, `van_ban`, `mo_van_ban_goc`,
`doc_van_ban`, `tra_cuu_web`, `hoi_lai`, `tinh_ngay`, `chuyen_gia`. Ngân sách mỗi câu: 8 bước,
60.000 token đầu vào, 12 lượt LLM. Câu trả lời cuối là JSON gồm các ý và id trích dẫn. Code kiểm
tra mọi id đã được đọc và mọi ý về luật đều có căn cứ; sai thì cho model sửa một lần, còn sai thì
bỏ ý đó và nói rõ. Model chính hết lượt gói miễn phí trong ngày thì chuyển lần lượt sang
`gemini-3.1-flash-lite` (hạn mức riêng) rồi Ollama (`fallback` trong `config.toml`; bản công khai
bỏ Ollama vì máy chủ chỉ có CPU).

**Cờ lỗi thời** (`engine/graph.py`): điều bị gắn cờ khi văn bản gốc của nó bị một văn bản khác
trong bộ vbpl thay thế, bãi bỏ hoặc sửa đổi (tìm thấy trong toàn văn), mà văn bản đó chưa có trong
ghi chú nguồn của điều. Các sửa đổi đã nêu trong ghi chú nguồn không tính, vì pháp điển đã cập
nhật chúng vào nội dung điều.

## Eval

Bộ eval 300 câu, 6 nhóm (`eval/datasets/`):

| Nhóm | Số câu | Nguồn |
|---|---|---|
| `don_gian` | 120 | hdpl, trích dẫn nối được tới điều |
| `doi_thuong` | 50 | hdpl, câu người dân tự viết |
| `nhieu_de_muc` | 40 | hdpl, điều vàng thuộc từ hai đề mục trở lên |
| `loi_thoi` | 30 | Sinh từ điều có cờ lỗi thời mạnh |
| `hoi_lai` | 30 | Tự viết, thiếu dữ kiện quan trọng |
| `tu_choi` | 30 | Tự viết: văn bản địa phương, vụ việc cụ thể, ngoài pháp luật |

Cả 300 câu đã duyệt bằng mô hình ngôn ngữ, chủ dự án kiểm lại toàn bộ: giữ 214, bỏ 86; lý do từng
câu trong trường `ghi_chu_duyet`, cách duyệt ở [`eval/datasets/DUYET.md`](eval/datasets/DUYET.md).
Các số liệu dưới đây đo trên cả 300 câu, trước khi lọc; `--chi-da-duyet` chỉ chạy câu đã giữ.
Báo cáo mới nhất:
[`eval/reports/BAO_CAO.md`](eval/reports/BAO_CAO.md). Baseline chỉ FTS trên 240 câu có điều
vàng: Recall@5 0,399, Recall@20 0,554, MRR 0,530. Agent trên 60 câu (`make eval-quick`):

| | Recall@20 | Precision trích dẫn | Recall trích dẫn | Hành vi đúng | Ý chính (model chấm) | p50 |
|---|---|---|---|---|---|---|
| Gemini 3.5 Flash-Lite, prompt v2, đọc kèm 3, xếp lại theo nghĩa | 0,637 | 0,629 | 0,441 | 0,933 | 0,643 | 4,4 s |
| Gemini 3.5 Flash-Lite, prompt v2 | 0,596 | 0,647 | 0,458 | 0,950 | 0,583 | 5,4 s |
| Gemini 3.5 Flash-Lite, prompt v1 | 0,535 | 0,712 | 0,340 | 0,867 | 0,545 | 4,9 s |
| Qwen2.5 7B (local), prompt v1 | 0,412 | 0,502 | 0,102 | 0,733 | 0,330 | 8,6 s |

Eval đầy đủ (Gemini, prompt v2) chốt ở 256/300 câu, thiếu 20 câu `hoi_lai` và 24 câu `tu_choi`
vì hết hạn mức: Recall@20 0,519 (FTS đơn thuần 0,554 trên cùng 240 câu có điều vàng), precision
trích dẫn 0,672, recall trích dẫn 0,392, hành vi đúng 0,910, ý chính 0,594, p50 7,2 s, p95 28 s.

Truy xuất theo nghĩa (cổng G2): xếp lại top 100 FTS bằng vector `bge-m3` lưu trong `legal.db`
nâng Recall@20 trên 240 câu có điều vàng từ 0,555 lên 0,617 (bộ dev 300 câu: 0,515 → 0,562),
thêm khoảng 90 ms mỗi lần tìm. Không dùng vector DB hay `sqlite-vec`: ghép tìm vector trên cả kho
chỉ tăng Recall@100. Phân tích trong báo cáo kỹ thuật (`python -m eval.phan_tich_truot`).
Chỉ tính 161 câu đã giữ sau duyệt và có điều vàng: FTS Recall@20 0,653, xếp lại theo nghĩa 0,712.
Trên agent (dòng đầu bảng, cùng với `tim_kiem` tự đọc 3 kết quả đầu): Recall@20 0,596 → 0,637,
ý chính 0,583 → 0,643, p95 12,9 s → 9,3 s, ít lượt gọi LLM hơn; precision và recall trích dẫn
giảm khoảng 0,02, hỏng thêm 1 câu hành vi.

Baseline để chặn hồi quy là dòng đầu (`eval/reports/baseline-agent-quick.json`):
`python -m eval.regress eval/reports/<mới>.json --baseline eval/reports/baseline-agent-quick.json`.
Dung sai trong `config.toml` `[eval.dung_sai]`: khoảng một độ lệch chuẩn bootstrap của từng chỉ
số trên 60 câu (0,05 cho recall, MRR, precision; hành vi đúng 0,035, tức tối đa 2 câu), nới theo
cỡ nhóm khi so từng nhóm.

Điểm ý chính do Qwen2.5 7B chấm. Đối chiếu với 50 câu chấm tham chiếu theo từng ý bằng một model
lớn hơn, đã được chủ dự án kiểm lại (`eval/cham/cham_50.jsonl`): Qwen khớp 81% số ý và 71% số câu
(lệch không quá 0,25), nhưng chấm dễ hơn khoảng 0,1 điểm (0,52 so với 0,41). Vì vậy điểm ý chính
chỉ dùng để so giữa các lượt chạy, không phải tỷ lệ đúng tuyệt đối.

Demo 10 câu qua API (`make demo`, [kịch bản](docs/demo.md)): 10/10 câu đúng hành vi, p50 3,2 s,
p95 4,1 s khi hỏi cách nhau 20 giây.

Chi tiết, độ trễ và giới hạn trong [báo cáo kỹ thuật](docs/bao_cao_ky_thuat.md).

## Cấu trúc

```
ingest/    tải HF, đọc pháp điển, khớp văn bản vbpl
pipeline/  build_db, summarize_nodes, embed_nodes, make_eval
engine/    store (legal.db, logs.db), userstore (Postgres hoặc user.db), graph (RAM), search (FTS5),
           vectors (xếp lại theo nghĩa), dong_nghia.tsv
agent/     llm, tools, loop, policies, citations, web, cli, prompts/*.md
api/       main (FastAPI), sse, quota, client_ip, turnstile, admin (/quan-tri)
db/        migrations/NNNN_*.sql, migrate, import_logs, don_du_lieu
web/       Vite + React
eval/      datasets, run_eval, metrics, judge, regress, report_page, phan_tich_truot, phan_hoi_eval,
           reports/
docs/      bao_cao_ky_thuat, demo, trien_khai, kien_truc.svg
tests/     fixtures nhỏ, chạy không cần dữ liệu thật; phần Postgres cần TEST_PG_URL
```

Ràng buộc và quy ước: [`CLAUDE.md`](CLAUDE.md). Báo cáo kỹ thuật:
[`docs/bao_cao_ky_thuat.md`](docs/bao_cao_ky_thuat.md).

## Nguồn và bản quyền

Bộ pháp điển do Bộ Tư pháp xây dựng, được khai thác miễn phí. Toàn văn văn bản và hỏi đáp trong
các bộ `vbpl`, `hdpl` lấy từ thuvienphapluat.vn và thuộc bản quyền của trang đó. Repo chỉ có script
tải, không phân phối lại dữ liệu.

Bản công khai không hiển thị toàn văn. Agent vẫn đọc văn bản gốc để trả lời, nhưng người dùng chỉ
thấy số hiệu kèm liên kết tới trang gốc; tool mở toàn văn bị tắt và API toàn văn trả 403. Toàn văn
chỉ hiện khi chạy trên máy local.
