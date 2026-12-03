# Legal RAG v2

Trợ lý hỏi đáp pháp luật tiếng Việt. Agent tự chọn tool để tra Bộ pháp điển, trả lời có trích dẫn tới từng Điều.
Kế hoạch đầy đủ: https://claude.ai/artifact/LSvaJR5ctG3MoRgYYhkLET

Giai đoạn 1 (bản demo CV chạy localhost) đã xong, trừ video demo. Giai đoạn 2 đã xong: đưa lên web
công khai với chi phí 0 đ qua Tailscale Funnel, Postgres chỉ cho dữ liệu người dùng, tính năng phản
hồi và trang quản trị. Chi tiết ở mục "Giai đoạn 2" bên dưới; cách triển khai ở `docs/trien_khai.md`.
Giai đoạn 3 đã xong: xóa hội thoại, đếm lượt, câu trả lời dạng bảng, giao diện mới, đăng nhập quản
trị bằng form; hai thử nghiệm truy xuất không áp dụng (mục "Tiến độ").

## Ràng buộc (không tự ý đổi)

- Máy chủ là một máy ở nhà, chỉ bật khi demo hoặc phỏng vấn: máy bàn chỉ có CPU (Linux Mint, có thể
  chuyển sang Windows) hoặc laptop Ubuntu với RTX 4060 8 GB. Mọi thứ chạy bằng Docker Compose, để
  chạy được trên cả Linux lẫn Windows (Docker Desktop + WSL2). Bước nặng (build, embed, summarize,
  eval) vẫn chạy trên laptop; máy chủ chỉ nhận file `data/legal.db` đã dựng sẵn.
- Chi phí 0 đ: không VPS, không mua tên miền, Gemini gói miễn phí với một khóa duy nhất.
  - Đưa ra Internet bằng Tailscale Funnel (URL cố định `*.ts.net`).
  - Không dùng Cloudflare quick tunnel cho bản công khai: không hỗ trợ SSE (`/api/chat` dùng SSE),
    chỉ dành cho thử nghiệm.
  - Không xoay nhiều khóa hoặc nhiều dự án Google để cộng dồn hạn mức (đã bị Google đình chỉ, xem
    `docs/bao_cao_ky_thuat.md`).
- Không crawl. Việc cập nhật luật đang được nghiên cứu riêng, chưa giao cho phiên code.
- Dữ liệu pháp luật chỉ lấy từ Hugging Face và ghim theo revision (SHA trong `config.toml`):
  - `tmquan/phapdien-moj-gov-vn`: cây pháp điển, nội dung Điều. Bỏ cột embedding.
  - `tmquan/thuvienphapluat-vn-vbpl`: metadata, toàn văn markdown, trích dẫn và quan hệ văn bản.
    - Thay cho `tmquan/vbpl-vn` (không còn trên HF). Nguồn là thuvienphapluat.vn, không phải vbpl.vn.
    - Chỉ tải bản tiếng Việt, section `van-ban`.
    - `doc_number` thiếu nhiều: lấy số hiệu từ phần đầu `vn_text`.
    - `status` chỉ có ở khoảng 3,5% dòng: coi như không có tình trạng hiệu lực.
    - Toàn văn thuộc bản quyền thuvienphapluat.vn. Ở chế độ công khai không hiển thị toàn văn cho
      người dùng (xem mục A).
  - `tmquan/thuvienphapluat-vn-hdpl`, `tmquan/pbgdpl-vn-legal-qna` và VLQA: chỉ dùng làm eval,
    không hiển thị.
- Lưu trữ có hai loại, mỗi loại một việc:
  - SQLite cho dữ liệu pháp luật: `data/legal.db` (chỉ đọc lúc chạy, thay cả file khi build lại).
  - SQLite cho dữ liệu vận hành: `data/logs.db`, chỉ còn `llm_usage` và `llm_cache`.
  - Postgres chỉ cho dữ liệu do người dùng tạo ra: phiên, câu hỏi, các bước, phản hồi.
  - Không đưa dữ liệu pháp luật vào Postgres. Không dùng pgvector, Neo4j hay vector DB.
  - Vector `bge-m3` (bảng `vec_dieu` trong `legal.db`, int8) chỉ để xếp lại top 100 kết quả FTS
    (đã chốt ở cổng G2).
- Graph engine tự viết trong `engine/graph.py`, nạp cạnh vào RAM.
- Mọi lời gọi LLM đi qua `agent/llm.py`: Gemini (mặc định, gói miễn phí), Claude, Ollama. Đổi bằng `config.toml`.
- Chỉ `doc_dieu` và `doc_van_ban` là nguồn được trích dẫn. Kiểm tra trích dẫn bằng code, không dùng LLM.
- Gói miễn phí của Gemini có hạn mức theo ngày: đếm lượt gọi, cache, chạy eval theo lô.
- Người dùng thật có thể kể hoàn cảnh riêng:
  - Không lưu IP thô: chỉ lưu băm có muối, muối đổi mỗi ngày.
  - Câu hỏi có hạn lưu (mặc định 90 ngày).
  - Giao diện báo trước rằng câu hỏi được gửi tới Google Gemini gói miễn phí, nơi dữ liệu có thể được
    dùng để cải thiện sản phẩm, và khuyên không nhập thông tin cá nhân.

## Cấu trúc

```
ingest/    download.py, phapdien.py, vbpl.py
pipeline/  build_db.py, summarize_nodes.py, embed_nodes.py, make_eval.py
engine/    store.py, graph.py, search.py, vectors.py, userstore.py
agent/     tools.py, loop.py, llm.py, policies.py, citations.py, web.py, cli.py, prompts/*.md
api/       main.py, sse.py, quota.py, client_ip.py, turnstile.py, admin.py
db/        migrations/NNNN_*.sql, migrate.py (chỉ Postgres), import_logs.py, don_du_lieu.py
web/       Vite + React
eval/      datasets/*.jsonl, run_eval.py, metrics.py, judge.py, regress.py, report_page.py, demo.py,
           phan_hoi_eval.py, phan_tich_truot.py, dev/, bang/, cham/, demo/, thu_nghiem/, reports/
docs/      bao_cao_ky_thuat.md, demo.md, trien_khai.md, kien_truc.svg
tests/     fixtures/, test_*.py
data/      không commit, trừ data/summaries.jsonl
```

## Lệnh

```
make setup        # uv sync, cài frontend
make test         # pytest + ruff, chỉ dùng tests/fixtures (test Postgres tự bỏ qua nếu không có TEST_PG_URL)
make ingest       # tải parquet HF vào data/hf/<revision>/
make build        # dựng data/legal.db và báo cáo build
make summarize    # tóm tắt đề mục, chương bằng Ollama
make embed        # vector bge-m3 cho mọi điều vào legal.db (Ollama), có bộ đệm
make eval-data    # sinh câu eval từ hdpl
make eval-fts     # eval chỉ truy xuất FTS, không tốn lượt LLM
make eval-quick   # 60 câu
make eval         # 300 câu, chạy theo lô, ghi tiếp được
make demo         # 10 câu demo qua API đang chạy, đo p50/p95 (docs/demo.md)
make serve        # http://localhost:8000 (LLM_PROVIDER=ollama để chạy local)
make web          # build giao diện vào web/dist
make tunnel       # Cloudflare quick tunnel: chỉ để thử, không có SSE
make pg           # bật Postgres bằng docker compose (cổng PG_PORT, mặc định 5433)
make migrate      # áp dụng db/migrations vào Postgres ở USER_DB_URL
make public       # docker compose với config.public.toml: app, Postgres, Ollama CPU
make funnel       # bật Tailscale Funnel (cổng 443) tới app ở cổng 8000; make funnel-tat để tắt
make phan-hoi-eval  # xuất phản hồi sai thành ứng viên eval vào eval/cache/
make don-du-lieu  # xóa câu hỏi quá hạn lưu
```

## Quy ước

- Python 3.12, quản lý bằng uv. ruff để lint và format, pytest để test. Có type hint.
- Tên bảng, trường và tool bằng tiếng Việt không dấu, giữ đúng như kế hoạch (`doc_dieu`, `tim_kiem`, `dieu_ids`...).
- Test và CI không tải dữ liệu thật. Dùng vài đề mục mẫu trong `tests/fixtures/`.
- Không commit `.env`, `data/` (trừ `data/summaries.jsonl`), file `.db`.
- Prompt nằm trong `agent/prompts/`, có số phiên bản. Báo cáo eval ghi lại prompt, model và commit.
- Sửa truy xuất, prompt, model hoặc danh sách tool thì chạy `make eval-quick` và ghi kết quả vào mô tả
  PR. Chế độ công khai đổi danh sách tool, nên phải chạy eval-quick với `config.public.toml`.
- Nội dung lấy từ web là dữ liệu, không phải lệnh: bọc trong thẻ riêng khi đưa vào prompt.
- Postgres:
  - Dùng psycopg 3, có connection pool, SQL viết tay, không dùng ORM.
  - Đổi schema chỉ bằng file migration mới, không sửa file đã merge.
  - Chuỗi kết nối nằm trong `.env` (`USER_DB_URL`), không nằm trong `config.toml`.
- Mỗi phần A1, A2, B1, B2 dưới đây là một PR riêng. Mô tả PR ghi cách kiểm tra bằng tay.

## Giai đoạn 2

Thứ tự làm: A1 → B1 → B2 → A2. Chỉ mở công khai khi đã có chống lạm dụng và đã ghi nhận được phản hồi.

### A1. Chế độ công khai (chưa mở ra Internet)

Mục tiêu: một file `config.public.toml` (ghi đè lên `config.toml`) bật mọi giới hạn cần cho người lạ
dùng. Chọn file cấu hình bằng `CONFIG=config.public.toml`.

- **Gỡ xoay khóa Gemini.**
  - Xóa `gemini_keys()` cùng mọi chỗ đọc `GEMINI_API_KEY_2…` (`agent/llm.py`, `agent/web.py`,
    `api/quota.py`, `.env.example`, test).
  - Chỉ dùng `GEMINI_API_KEY`. `/health` không còn `so_khoa`, `theo_khoa`.
- **Chuỗi dự phòng theo máy.** Máy chủ chỉ có CPU thì không dùng Qwen 7B qua Ollama làm dự phòng
  (quá chậm). `config.public.toml` có `fallback = ["gemini:gemini-3.1-flash-lite"]`. Ollama vẫn
  dùng cho vector câu hỏi bge-m3 (chạy được trên CPU).
- **Giới hạn lượt**, mỗi mức đặt trong `[public]`:
  - Theo IP: 3 câu mỗi phút, 20 câu mỗi ngày.
  - Theo phiên: giữ `session_max_questions`.
  - Ngân sách cả ngày: khi lượt Gemini còn lại dưới `du_tru` (mặc định 40), ngừng nhận câu mới.
    Báo "đã hết lượt hôm nay, hạn mức làm mới lúc 15:00 giờ Việt Nam" (tính theo `pacific_day`).
  - Bộ đếm giữ trong RAM là đủ, vì chỉ chạy một tiến trình.
- **IP thật.** Xác minh trong tài liệu Tailscale header nào Funnel gắn vào request (IP người gọi, dấu
  hiệu request đi qua Funnel). Chỉ tin header đó khi request tới từ proxy local. Có test.
- **Tắt hoặc ẩn khi công khai:**
  - `/docs`, `/redoc`, `/openapi.json`.
  - `GET /api/van-ban/{id}/toan-van` trả 403.
  - Tool `mo_van_ban_goc` bỏ khỏi danh sách tool.
  - Khung bên chỉ hiện metadata văn bản kèm liên kết `url` gốc.
  - `doc_van_ban` vẫn cho agent đọc. Trích dẫn tới văn bản gốc hiện số hiệu kèm liên kết, không hiện
    đoạn văn.
- **Turnstile của Cloudflare (tùy chọn).** Miễn phí, không cần tên miền trên Cloudflare. Bật khi có
  `TURNSTILE_SITE_KEY` và `TURNSTILE_SECRET` trong `.env`. Kiểm token ở câu đầu của mỗi phiên.
- **Thông báo quyền riêng tư.**
  - Hộp thông báo ở lần đầu mở trang (nội dung như mục Ràng buộc), lưu trạng thái "đã đọc" trong
    `localStorage`.
  - Thêm trang `/quyen-rieng-tu` nói rõ: lưu gì, lưu bao lâu, cách xin xóa.
  - Giữ dòng "Nội dung do AI tạo, không phải tư vấn pháp lý".
- **Xong khi:**
  - Có test cho từng giới hạn, cho 403 toàn văn và cho việc ẩn `/docs` ở chế độ công khai.
  - `make eval-quick` với `CONFIG=config.public.toml` không tụt quá dung sai `[eval.dung_sai]` so với
    baseline.

### B1. Postgres cho dữ liệu người dùng

Mục tiêu: chuyển `queries`, `steps`, `feedback` khỏi `logs.db` sang Postgres. `logs.db` chỉ còn
`llm_usage` và `llm_cache`.

- **`engine/userstore.py`.**
  - Một `Protocol` `UserStore` với hai bản cài đặt có cùng hành vi:
    - `PgUserStore`: chạy thật.
    - `SqliteUserStore` (`data/user.db`): khi không có `USER_DB_URL`, để `make serve` và test vẫn
      chạy không cần Docker.
  - API và agent chỉ gọi qua `UserStore`.
- **Schema** (`db/migrations/0001_init.sql`):
  - `phien(id uuid pk, tao_luc, ip_bam)`
  - `cau_hoi(id bigserial pk, phien_id, tao_luc, noi_dung, tra_loi jsonb, model, prompt, so_lan_goi,
    token_vao, token_ra, ms, loi)`
  - `buoc(cau_hoi_id, n, tool, tham_so jsonb, ket_qua_tom_tat, ms, pk(cau_hoi_id, n))`
  - `phan_hoi(id bigserial pk, cau_hoi_id, phien_id, tao_luc, dung bool, ly_do text[], dieu_id text
    null, ghi_chu, trang_thai)`
    - `ly_do` thuộc tập: `trich_dan_sai`, `thieu_can_cu`, `sai_noi_dung`, `loi_thoi`,
      `khong_hieu_cau_hoi`, `khac`.
    - `trang_thai` thuộc tập: `moi`, `da_xem`, `dua_vao_eval`, `bo_qua`.
  - Có chỉ mục theo `tao_luc` và `trang_thai`.
  - Bảng `schema_migrations`, do `db/migrate.py` quản lý.
- **Docker Compose:** thêm service `postgres` (image chính thức, ghim phiên bản, volume riêng, chỉ mở
  cổng trên `127.0.0.1`), cùng `make pg` và `make migrate`.
- **Script chuyển dữ liệu một lần:** đọc `queries`, `steps`, `feedback` cũ trong `logs.db` và chép
  sang Postgres. Chạy lại không tạo bản trùng.
- **Hạn lưu:** `make don-du-lieu` xóa `cau_hoi` quá `[user_db] han_luu_ngay` (mặc định 90). Phản hồi
  đã đưa vào eval giữ lại, nhưng xóa `noi_dung` câu hỏi gốc nếu chưa được ẩn danh.
- **Test:**
  - Bộ test hợp đồng chạy chung cho cả hai bản cài đặt.
  - Phần Postgres chỉ chạy khi có `TEST_PG_URL`.
  - CI thêm service Postgres và đặt `TEST_PG_URL`.

### B2. Tính năng phản hồi

- **Dưới mỗi câu trả lời:** 👍 / 👎.
  - 👎 mở form gồm các chip `ly_do` và ô ghi chú (tối đa 2000 ký tự, nhắc không ghi thông tin cá nhân).
  - Mỗi phiên chỉ có một phản hồi cho mỗi câu hỏi: gửi lại thì cập nhật bản cũ.
- **Ở khung bên khi mở một điều được trích:** nút "Trích dẫn này không đúng". Nút này ghi `phan_hoi`
  có `dieu_id` và `ly_do = {trich_dan_sai}`.
- **Trang quản trị `/quan-tri`** (`api/admin.py`):
  - Cần `ADMIN_USER` và `ADMIN_PASS`, đồng thời từ chối mọi request đi qua Funnel (chỉ mở được từ
    máy chủ hoặc trong tailnet).
  - Danh sách phản hồi, lọc theo `ly_do` và `trang_thai`.
  - Xem câu hỏi, câu trả lời, các bước tool. Đổi `trang_thai`.
  - Thống kê: số câu mỗi ngày, tỷ lệ 👍, các lý do hay gặp, lượt Gemini đã dùng.
- **`make phan-hoi-eval`:**
  - Xuất phản hồi có `trang_thai = da_xem` và `dung = false` thành ứng viên eval
    (`eval/cache/ung_vien_tu_phan_hoi.jsonl`), đúng định dạng `eval/datasets`, với `"duyet": null`.
  - Không bao giờ tự thêm vào `eval/datasets/`: người phải duyệt và ẩn danh câu hỏi trước khi commit.
- **Xong khi:**
  - Có test API cho gửi, cập nhật phản hồi, quyền vào trang quản trị và xuất ứng viên.
  - Build giao diện qua CI.

### A2. Mở ra Internet bằng Tailscale Funnel

- **`docs/trien_khai.md`:** cách cài Docker, Tailscale, bật Funnel trên Linux và Windows.
  - Chép `legal.db` từ laptop sang máy chủ.
  - Tạo `.env`.
  - Chạy `make public`, `make migrate`, `make funnel`.
  - Kiểm tra `/health` từ mạng ngoài.
- **`make funnel`:** bật Funnel tới cổng app, cổng nghe là một trong các cổng Funnel cho phép.
- **Kiểm tra SSE qua Funnel bằng một câu hỏi thật.** Nếu bị đệm (chữ không hiện dần), thêm chế độ trả
  JSON một lần (`/api/chat?stream=0`). Giao diện tự chuyển sang chế độ này khi không nhận được sự kiện
  đầu tiên trong 10 giây.
- **Trang giới thiệu tĩnh (tùy chọn)** trên GitHub Pages hoặc Cloudflare Pages, miễn phí và luôn bật:
  - Gọi `/health` của URL Funnel để hiện "đang bật" hoặc "đang tắt".
  - Khi đang tắt thì hiện ảnh chụp, video demo và kết quả eval.
  - Đây là link để ghi vào CV.
- **Xong khi:** người ngoài mạng hỏi được một câu qua URL `*.ts.net`, thấy chữ hiện dần và gửi được
  phản hồi. Trang quản trị không mở được qua URL đó.

## Tiến độ

- [x] Tuần 1: repo, nạp dữ liệu, `build_db.py` bản đầu, 100 câu eval
- [x] Tuần 2: graph engine, FTS5, tóm tắt nút
  - Cổng G1: baseline FTS R@5 0,399, R@20 0,554.
- [x] Tuần 3: agent và 11 tool, bộ eval 300 câu
  - Bộ eval duyệt bằng model: giữ 214, bỏ 86; chủ dự án kiểm lại toàn bộ ngày 02/12/2026
    (`eval/datasets/DUYET.md`).
- [x] Tuần 4: eval đầy đủ, tối ưu (cổng G2)
  - Đã có công cụ: run_eval, judge, regress; đã chạy eval-quick với Ollama và Gemini 3.5 Flash-Lite.
  - Baseline prompt v2: R@20 0,596, precision trích dẫn 0,647, hành vi đúng 0,950.
  - Eval đầy đủ chốt ở 256/300 câu: R@20 0,519 (FTS 0,554), precision 0,672, hành vi 0,910.
  - Đã phân tích điều vàng bị trượt (`eval/phan_tich_truot.py`) và có bộ dev 300 câu (`eval/dev/`).
  - Đã thêm đọc kèm 3 kết quả đầu (`doc_kem`) và xếp lại top 100 FTS theo nghĩa (bge-m3): R@20 của FTS
    0,555 → 0,617.
  - Baseline mới (`eval/reports/baseline-agent-quick.json`), eval-quick có cả hai thay đổi trên:
    R@20 0,637, precision 0,629, hành vi 0,933, ý chính 0,643, p95 9,3 s.
  - 50 câu đối chiếu cho model chấm (`eval/cham/`, chấm bằng model, chủ dự án kiểm lại cả 50 câu):
    Qwen khớp 81% số ý, chấm dễ hơn khoảng 0,1 (`eval.judge dong-y --chi-da-duyet`, 45 câu so được).
  - Dung sai hồi quy chốt trong `[eval.dung_sai]`.
- [x] Tuần 5: API và giao diện (cổng G3)
  - Chạy trên localhost. 10 câu demo (`make demo`, `docs/demo.md`) qua `/api/chat`: 10/10 đúng hành
    vi, p50 3,2 s, p95 4,1 s.
- [ ] Tuần 6: Docker, README, video demo (cổng G4)
  - Đã có Docker, README, sơ đồ. Còn lại: video demo.
- [x] Giai đoạn 2
  - [x] A1: chế độ công khai, gỡ xoay khóa Gemini
    - `config.public.toml`; eval-quick với cấu hình này đạt so với baseline (R@20 0,602, precision
      0,650, hành vi 0,950, ý chính 0,672, p95 9,7 s; `eval/reports/2026-12-01-204206d-agent-quick.json`).
  - [x] B1: Postgres cho dữ liệu người dùng
    - `engine/userstore.py` (Postgres và SQLite, chung bộ test hợp đồng), `db/migrate.py`,
      `db/import_logs.py`, `make pg`, `make migrate`, `make don-du-lieu`; CI có service Postgres.
    - Hạn lưu 90 ngày: server tự dọn lúc khởi động và mỗi 6 giờ.
    - Postgres chạy ở cổng 5433 trên máy (`PG_PORT`), vì 5432 có thể đã bị dự án khác dùng.
    - Trong Docker, request tới app từ gateway của bridge (ví dụ `172.19.0.1`): A2 phải thêm dải
      này vào `proxy_tin_cay`.
  - [x] B2: tính năng phản hồi và trang quản trị
    - 👍/👎 với lý do và ghi chú, nút "Trích dẫn này không đúng", `/quan-tri` (HTML render ở server,
      404 khi đi qua Funnel, có tìm và xóa câu hỏi theo yêu cầu), `make phan-hoi-eval`.
    - Migration `0002`: mỗi phiên một phản hồi cho mỗi câu hỏi và mỗi điều; SQLite nâng cấp bằng
      `PRAGMA user_version`.
  - [x] A2: mở ra Internet bằng Tailscale Funnel
    - `docs/trien_khai.md`, `make public` (app, Postgres, Ollama CPU), `make funnel`, mạng compose cố
      định 172.30.77.0/24 với gateway trong `proxy_tin_cay`, chế độ JSON `?stream=0` và giao diện tự
      chuyển khi không có sự kiện SSE đầu trong 10 giây.
    - Thử trong Docker: đếm lượt theo IP đúng, SSE hiện dần, `/quan-tri` 404 với header Funnel. Thử
      qua Funnel thật từ mạng ngoài do chủ dự án làm trước khi merge PR #9.
    - Còn lại (tùy chọn): trang giới thiệu tĩnh trên GitHub Pages, làm sau khi có video demo.
- [x] Giai đoạn 3: trải nghiệm người dùng và thử nghiệm truy xuất
  - [x] C1 (#12): mỗi hội thoại có mã phiên riêng, xóa hội thoại trên trình duyệt và máy chủ.
  - [x] C2 (#13): `GET /api/luot`, dòng "Còn N/20 câu hôm nay" dưới ô nhập, token và thời gian mỗi
    câu ở `/quan-tri`.
  - [x] C3 (#14): câu trả lời dạng bảng (`Draft.bang`, kiểm trích dẫn từng hàng, cột "Căn cứ"),
    bộ `eval/bang/`, chỉ số `co_bang`.
    - Prompt `he_thong_v3` là mặc định từ PR bật v3: so với lượt v2 không cache (3/12) thì đạt
      dung sai ở mọi chỉ số, cả cấu hình thường lẫn công khai. Ở cấu hình thường cả hai prompt đều tụt
      ý chính và p95 so với baseline 30/11, do phía Gemini (`docs/bao_cao_ky_thuat.md`).
  - [x] C4 (#15): giao diện tổng thể (lịch sử nhóm theo ngày, xem trước trích dẫn, sáng/tối, phím
    tắt) và đăng nhập quản trị bằng form, cookie ký HMAC.
  - [x] C5 (#16): tách từ pyvi và cross-encoder `bge-reranker-v2-m3` đều không áp dụng (kết quả
    trong `docs/bao_cao_ky_thuat.md`, script trong `eval/thu_nghiem/`).
  - Bật `he_thong_v3` (#17). Báo cáo eval có tên lượt (`--ten`) trong tên file.
  - Từ 03/12/2026 bản công khai chạy trên laptop (`make public` với `ollama-cpu`, Docker chưa có
    runtime NVIDIA), đã thử qua Funnel từ mạng ngoài.
  - Còn mở: đo lại baseline eval-quick khi độ trễ Gemini ổn định (p95 hiện gấp khoảng 3 lần
    baseline 30/11).
