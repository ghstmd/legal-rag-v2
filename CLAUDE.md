# Legal RAG v2

Trợ lý hỏi đáp pháp luật tiếng Việt. Agent tự chọn tool để tra Bộ pháp điển, trả lời có trích dẫn tới từng Điều.
Kế hoạch đầy đủ: https://claude.ai/artifact/LSvaJR5ctG3MoRgYYhkLET

Giai đoạn 1–3 đã xong (tóm tắt ở mục "Đã xong"). Đang làm **Giai đoạn 4: crawl vbpl.vn**, để có tình
trạng hiệu lực chính thức và văn bản mới, mỗi lần cập nhật chỉ tải lại phần thật sự đổi.

## Ràng buộc (không tự ý đổi)

- Máy chủ là một máy ở nhà, chỉ bật khi demo hoặc phỏng vấn: máy bàn chỉ có CPU (Linux Mint, có thể
  chuyển sang Windows) hoặc laptop Ubuntu với RTX 4060 8 GB. Mọi thứ chạy bằng Docker Compose. Bước
  nặng (crawl, build, embed, summarize, eval) chạy trên laptop; máy chủ chỉ nhận `data/legal.db`.
- Chi phí 0 đ: không VPS, không mua tên miền, Gemini gói miễn phí với một khóa duy nhất.
  - Đưa ra Internet bằng Tailscale Funnel (URL cố định `*.ts.net`). Cloudflare quick tunnel chỉ để
    thử: không hỗ trợ SSE.
  - Không xoay nhiều khóa hoặc nhiều dự án Google để cộng dồn hạn mức (đã bị Google đình chỉ, xem
    `docs/bao_cao_ky_thuat.md`).
- **Crawl chỉ một trang: vbpl.vn, đúng quy tắc ở mục "Giai đoạn 4 / Quy tắc crawl".**
  - Không crawl trang nào khác (thuvienphapluat.vn, phapdien.moj.gov.vn, chinhphu.vn…).
  - Không gọi `/api/` của vbpl.vn (`robots.txt` cấm) và không gọi `vbpl-bientap-gateway.moj.gov.vn`.
- Nguồn dữ liệu pháp luật:
  - **Hugging Face, ghim theo revision (SHA trong `config.toml`):**
    - `tmquan/phapdien-moj-gov-vn`: cây pháp điển, nội dung Điều. Bỏ cột embedding.
    - `tmquan/thuvienphapluat-vn-vbpl`: metadata, toàn văn, quan hệ văn bản; nguồn gốc là
      thuvienphapluat.vn.
      - Chỉ tải bản tiếng Việt, section `van-ban`.
      - `doc_number` thiếu nhiều: lấy số hiệu từ phần đầu `vn_text`.
      - `status` chỉ có ở khoảng 3,5% dòng.
      - Toàn văn thuộc bản quyền thuvienphapluat.vn: ở chế độ công khai không hiển thị toàn văn.
    - `tmquan/thuvienphapluat-vn-hdpl`, `tmquan/pbgdpl-vn-legal-qna`, VLQA: chỉ dùng làm eval.
  - **vbpl.vn (Cơ sở dữ liệu quốc gia về pháp luật, Bộ Tư pháp), qua crawl ở Giai đoạn 4:**
    metadata, tình trạng hiệu lực, toàn văn tách theo điều, khoản, điểm.
    - Theo Nghị định 52/2015/NĐ-CP, tổ chức và cá nhân được khai thác, sử dụng miễn phí, nên được hiển
      thị toàn văn cả ở chế độ công khai.
    - Luôn kèm dòng nguồn "Cơ sở dữ liệu quốc gia về pháp luật (vbpl.vn), Bộ Tư pháp" và liên kết tới
      trang gốc.
    - Văn bản có cả hai nguồn thì dùng bản vbpl.vn.
- Lưu trữ, mỗi loại một việc:
  - SQLite `data/legal.db`: dữ liệu pháp luật, chỉ đọc lúc chạy, thay cả file khi build lại.
  - SQLite `data/logs.db`: `llm_usage`, `llm_cache`.
  - Postgres: chỉ dữ liệu do người dùng tạo (phiên, câu hỏi, các bước, phản hồi).
  - SQLite `data/crawl/vbpl_state.db` cùng các thư mục `data/crawl/vbpl/{sitemap,html,parsed}/`: chỉ
    dùng khi crawl trên laptop, không dùng lúc phục vụ.
  - Không đưa dữ liệu pháp luật vào Postgres. Không dùng pgvector, Neo4j hay vector DB.
  - Vector `bge-m3` (bảng `vec_dieu`, int8) chỉ để xếp lại top 100 kết quả FTS.
- Graph engine tự viết trong `engine/graph.py`, nạp cạnh vào RAM.
- Mọi lời gọi LLM đi qua `agent/llm.py`. Đổi model bằng `config.toml`.
- Chỉ `doc_dieu` và `doc_van_ban` là nguồn được trích dẫn. Kiểm tra trích dẫn bằng code, không dùng LLM.
- Gói miễn phí của Gemini có hạn mức theo ngày: đếm lượt gọi, cache, chạy eval theo lô.
- Quyền riêng tư:
  - Không lưu IP thô, chỉ lưu băm có muối, muối đổi mỗi ngày.
  - Câu hỏi lưu tối đa 90 ngày.
  - Giao diện báo trước rằng câu hỏi được gửi tới Gemini gói miễn phí.

## Cấu trúc

```
ingest/    download.py, phapdien.py, vbpl.py (bộ HF thuvienphapluat)
crawl/     __main__.py (lệnh make crawl-*), fetch.py (quy tắc, Crawler), parse.py (tách trang),
           doi_chieu_vbpl.py (trạng thái, đối chiếu), ghep_noi.py (ItemID pháp điển)
pipeline/  build_db.py, summarize_nodes.py, embed_nodes.py, make_eval.py
engine/    store.py, graph.py, search.py, vectors.py, userstore.py
agent/     tools.py, loop.py, llm.py, policies.py, citations.py, web.py, cli.py, prompts/*.md
api/       main.py, sse.py, quota.py, client_ip.py, turnstile.py, admin.py
db/        migrations/NNNN_*.sql, migrate.py (chỉ Postgres), import_logs.py, don_du_lieu.py
web/       Vite + React
eval/      datasets/*.jsonl, run_eval.py, metrics.py, judge.py, regress.py, report_page.py, demo.py,
           phan_hoi_eval.py, phan_tich_truot.py, dev/, bang/, cham/, demo/, thu_nghiem/, reports/
docs/      bao_cao_ky_thuat.md, demo.md, trien_khai.md, kien_truc.svg
tests/     fixtures/ (có fixtures/vbpl/), test_*.py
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
make pg           # bật Postgres bằng docker compose (cổng PG_PORT, mặc định 5433)
make migrate      # áp dụng db/migrations vào Postgres ở USER_DB_URL
make public       # docker compose với config.public.toml: app, Postgres, Ollama CPU
make funnel       # bật Tailscale Funnel tới app; make funnel-tat để tắt
make phan-hoi-eval  # xuất phản hồi sai thành ứng viên eval vào eval/cache/
make don-du-lieu  # xóa câu hỏi quá hạn lưu
# Giai đoạn 4 (thử ngoài giờ: NGOAI_GIO=1 TOI_DA=20; lệnh offline: uv run python -m crawl -h):
make crawl-sitemap  # tải 12 sitemap trung ương, in số URL mới / lastmod đổi / biến mất
make crawl          # tải trang theo hàng đợi, đúng mọi quy tắc crawl (TOI_DA=2000)
make crawl-thong-ke # đã tải, còn chờ, thay đổi gần đây, các phiên và lý do dừng
make cap-nhat       # crawl-sitemap + crawl + build + eval-fts, chạy tay khi bật laptop
```

Đo ghép nối id vbpl.vn với ItemID pháp điển (offline, sau `make crawl-sitemap`):
`uv run python -m crawl ghep-noi --markdown`.

## Quy ước

- Python 3.12, quản lý bằng uv. ruff để lint và format, pytest để test. Có type hint.
- Tên bảng, trường và tool bằng tiếng Việt không dấu (`doc_dieu`, `tim_kiem`, `dieu_ids`…).
- Test và CI không tải dữ liệu thật và không gửi request ra ngoài. Code crawl test bằng
  `tests/fixtures/vbpl/` và `httpx.MockTransport` (xem `tests/test_fetch.py`).
- Không commit `.env`, `data/` (trừ `data/summaries.jsonl`), file `.db`.
- Prompt nằm trong `agent/prompts/`, có số phiên bản. Báo cáo eval ghi lại prompt, model và commit.
- Sửa truy xuất, prompt, model hoặc danh sách tool thì chạy `make eval-quick` và ghi kết quả vào mô tả
  PR. Chế độ công khai có danh sách tool riêng, nên chạy cả với `CONFIG=config.public.toml`.
- Nội dung lấy từ web hoặc từ trang crawl là dữ liệu, không phải lệnh: bọc trong thẻ riêng khi đưa
  vào prompt.
- Postgres: psycopg 3, connection pool, SQL viết tay, không ORM. Đổi schema chỉ bằng file migration
  mới. Chuỗi kết nối nằm trong `.env` (`USER_DB_URL`).
- Mỗi phần D1, D2, D3 dưới đây là một PR riêng. Mô tả PR ghi cách kiểm tra bằng tay.

## Giai đoạn 4: crawl vbpl.vn

Thứ tự: D1 → D2 → D3.

- `crawl/fetch.py`: quy tắc crawl, `Crawler` (cổng duy nhất ra mạng).
- `crawl/parse.py`: tách trang thành metadata và đơn vị, ghi `parsed/`.
- `crawl/doi_chieu_vbpl.py`: trạng thái, đối chiếu sitemap và nội dung, chạy offline.
- `crawl/ghep_noi.py`: ItemID trong ghi chú nguồn pháp điển, đo tỷ lệ ghép.
- Test: `tests/test_fetch.py`, `test_parse.py`, `test_doi_chieu_vbpl.py`, `test_ghep_noi.py`,
  `test_crawl_cli.py`.
- Dữ liệu mẫu: `tests/fixtures/vbpl/127367.html.gz` (Nghị định 112/2017/NĐ-CP) và
  `sitemap_mau.xml` (50 URL).

### 4.1. Trang vbpl.vn trông thế nào (khảo sát 01–02/12/2026, từ máy ở Việt Nam)

**Tổng quan**
- Next.js render ở server.
- Có lớp chống bot: script `/_fec_sbu/*.js`, cookie `FECW`/`FECWS`, reCAPTCHA. Header `Server: PWS/…`.
- GET với User-Agent riêng của dự án nhận 200. `curl` mặc định (HEAD, UA `curl/…`) nhận **403**.
- Trả gzip: trang khoảng 330 KB, tải về khoảng 41 KB.
- **Không có `ETag` hay `Last-Modified`.** Gửi GET có điều kiện vẫn nhận 200, nên không dùng tải có
  điều kiện.

**`robots.txt`**
```
User-Agent: *
Allow: /
Disallow: /api/
Disallow: /Pages/
Sitemap: https://vbpl.vn/sitemap.xml
```
Không có `Crawl-delay`.

**Sitemap**
- `/sitemap.xml` là sitemap index:
  - `/sitemap/0.xml`: 4 trang tĩnh.
  - `/sitemap/1.xml` tới `12.xml`: văn bản trung ương. **Chỉ lấy nhóm này.**
  - `/sitemap/13.xml` tới `36.xml`: văn bản địa phương, không lấy.
- Mỗi file tối đa 5.000 `<url>`, khoảng 4 MB. URL nào cũng có `<lastmod>` (ngày) và
  `changefreq=monthly`.
- Thành phần `1.xml`: thông tư 2.066, quyết định 777, nghị định 714, văn bản hợp nhất 597, thông tư
  liên tịch 301, nghị quyết 261, luật 161, còn lại là loại khác.
- `lastmod` 08/5/2026 có ở 2.146/5.000 URL (ngày chuyển hệ thống). Các URL còn lại trải từ tháng 5 tới
  cuối tháng 11.

**URL văn bản:** `https://vbpl.vn/van-ban/chi-tiet/{slug}--{id}`
- `slug` chứa loại và số hiệu, ví dụ `nghi-dinh-so-112-2017-nd-cp-quy-dinh-…`. Đủ để khớp sơ bộ, chưa
  chính xác.
- `id` dạng số (`127367`): văn bản chuyển từ vbpl cũ sang, có thể trùng `ItemID` cũ.
- `id` dạng UUID: văn bản nhập ở hệ thống mới, gồm gần hết văn bản hợp nhất.
- Một số id có hậu tố như `hhtquyetdinh_123`; cứ giữ nguyên chuỗi đó làm id.

**Dữ liệu trong trang văn bản**
- Nằm trong payload RSC: các thẻ `<script>self.__next_f.push([1,"…"])</script>`, mỗi chuỗi là một
  chuỗi JSON.
- Ghép tất cả chuỗi lại thì có object `"initialDoc": {…}`:

| Trường | Ví dụ (127367) | Ghi chú |
|---|---|---|
| `id` | `"127367"` | Trùng id trong URL. Khác thì là lỗi |
| `docNum` | `"112/2017/NĐ-CP"` | Số hiệu chính xác |
| `title` | `"Nghị định … quy định về …"` | Trích yếu |
| `docType.code` | `"NĐ"` | Loại văn bản |
| `issueDate`, `effFrom`, `effTo` | `2017-10-06…`, `2017-11-20…`, `null` | Ngày ban hành, ngày hiệu lực, ngày hết hiệu lực |
| `effStatus.code` | `"HHL1P"` | Tình trạng hiệu lực, xem bảng mã dưới |
| `organization`, `documentIssues` | Bộ Nội vụ; Chính phủ, người ký | |
| `documentMajors`, `documentFields` | Nội vụ; Công tác thanh niên | Ngành, lĩnh vực |
| `isConsolidatedDocument` | `false` | Có phải văn bản hợp nhất |
| `reviewStatus` | `"RV_DONE"` | |
| `documentContent.content` | `"$2b"` | Trỏ tới khối `2b:T<độ dài hex>,<HTML>` trong payload RSC |
| `updatedBy`, `updatedDate`, `publicDate`, `viewCount` | `"System Scheduler"`, hôm nay | **Bị tác vụ định kỳ của vbpl.vn đổi hằng ngày.** Không đưa vào mã băm |

- **Độ dài khối `T` tính theo byte UTF-8, không phải số ký tự.** `doi_chieu_vbpl.tach_trang` đã xử lý
  đúng.
- **Mã `effStatus.code`:**
  - `CHL`: còn hiệu lực.
  - `CCHL`: chưa có hiệu lực.
  - `HHL`: hết hiệu lực toàn bộ.
  - `HHL1P`: hết hiệu lực một phần.
  - `TNHL`: tạm ngưng hiệu lực.
  - `TNGHL1P`: tạm ngưng hiệu lực một phần.
- **Toàn văn:** mỗi đoạn là `<p>` có `id` UUID cố định và một class:
  - `prov-chapter` (Chương I…), `prov-article` (Điều 1. …), `prov-clause` (1. …), `prov-item` (a) …),
    `prov-content` (đoạn nội dung).
  - `parent-id` chỉ có ở khoảng một nửa số đoạn, nên cấp bậc dựng bằng ngăn xếp theo thứ tự đoạn.
  - Đoạn không có id, hoặc trùng id với đoạn trước (tiêu đề chương 2 dòng), được gộp vào đơn vị trước.
  - Bảng và phụ lục nằm ngoài các thẻ `prov-*`.
  - Kết quả với 127367: 5 chương, 16 điều, 46 khoản, 52 điểm, nhãn dạng "Điều 2 khoản 1 điểm a".
- **Không có trong HTML:**
  - Quan hệ giữa các văn bản: `provisionTree`, `references` là `null`. Tab "Lược đồ" và "Lịch sử"
    tải qua `/api/`, mà `/api/` bị cấm. Quan hệ vẫn lấy từ chính văn bản như `build_db.py` đang làm.
  - File PDF, DOC đính kèm chưa tải ở giai đoạn này.

### 4.2. Quy tắc crawl (bắt buộc, mỗi quy tắc có test)

Mỗi quy tắc dưới đây có trong `crawl/fetch.py`, kèm test trong `tests/test_fetch.py`. Sửa crawler
thì giữ nguyên hành vi và các test này.

1. **Phạm vi** (`Crawler.kiem_url`):
   - Chỉ `https://vbpl.vn`, chỉ `GET`.
   - Chỉ các đường dẫn `/robots.txt`, `/sitemap.xml`, `/sitemap/{1..12}.xml`,
     `/van-ban/chi-tiet/{slug}`.
   - Đọc `robots.txt` đầu mỗi phiên, không đọc được thì dừng. URL bị `Disallow` thì không tải, kể cả
     khi có trong sitemap.
   - Đọc robots theo RFC 9309 (`Robots`: quy tắc khớp dài nhất thắng). Không dùng
     `urllib.robotparser`: nó lấy quy tắc khớp đầu tiên, nên với dòng `Allow: /` của vbpl.vn nó cho
     phép cả `/api/`.
   - Kiểm tra trước khi gửi: URL sai thì không có request nào đi ra.
2. **Danh tính:** User-Agent cố định
   `legal-rag-v2 (du an ca nhan, phi thuong mai; lien he: <CRAWL_CONTACT>)`.
   - `CRAWL_CONTACT` là email, lấy từ `.env`; thiếu thì từ chối chạy.
   - Không giả User-Agent trình duyệt, không đổi User-Agent giữa chừng.
3. **Tốc độ** (`Crawler.cho`):
   - Một kết nối, tuần tự.
   - Nghỉ 4 giây cộng ngẫu nhiên 0–2 giây, tính từ lúc request trước kết thúc.
   - Timeout 60 giây. Gửi `Accept-Encoding: gzip`.
4. **Không vượt lớp chống bot:**
   - Giữ cookie trong một phiên như client bình thường.
   - Không đọc, sửa hay tự tạo cookie, token `FEC*`.
   - Không chạy JavaScript, không dùng trình duyệt headless, không đổi IP, không dùng proxy.
   - Không tự theo chuyển hướng: gặp 3xx thì dừng.
5. **Giới hạn mỗi phiên** (`Crawler.kiem_gio`, `--toi-da`):
   - Tối đa 2.000 trang văn bản.
   - Chỉ chạy trong 22:00–06:00 giờ Việt Nam.
   - `--ngoai-gio` chỉ để thử, với tối đa 20 trang.
6. **Dừng cả phiên và không chạy lại trong đêm đó** (`DungPhien`, `lan_dung_gan_nhat`):
   - Gặp 403, 429, 3xx hoặc mã HTTP lạ.
   - Gặp trang thử thách hoặc captcha (trang dưới 5 KB có chữ captcha/challenge).
   - 3 lỗi liên tiếp, gồm 5xx, lỗi mạng hoặc trang không tách được `initialDoc`.
   - Lý do dừng ghi vào bảng `phien` của `vbpl_state.db`, kèm `ma_dung`: `chan`, `loi` (không chạy
     lại trong đêm crawl, tính theo giờ Việt Nam), `khong_robots` (lỗi mạng hoặc 5xx khi đọc
     `robots.txt`), `mang` (lỗi mạng khi tải sitemap), `ngoai_gio`, `xong`, `ngoai_le`.
   - `khong_robots` và `mang` chỉ dừng phiên. Lần thứ hai trong cùng một đêm thì khóa đêm như
     `chan`, vì timeout lặp lại có thể là máy chủ lặng lẽ chặn. Timeout mở kết nối 20 s.
   - Một kết nối keep-alive giữ suốt phiên (`giu_ket_noi` 60 s, lớn hơn thời gian nghỉ). vbpl.vn
     bỏ lặng kết nối mới thứ hai mở trong vài giây từ cùng một IP (đo ngày 9/12/2026).
   - Gặp 403 thì **không thử bất kỳ cách nào khác để qua**: báo chủ dự án.
7. **Không chạy theo lịch tự động**, không chạy trong CI. Chủ dự án chạy tay `make cap-nhat`.

### 4.3. Đối chiếu để không tải trùng (`crawl/doi_chieu_vbpl.py`)

Trạng thái nằm trong `data/crawl/vbpl_state.db`:

| Bảng | Nội dung |
|---|---|
| `url` | Mọi URL đã thấy trong sitemap: id, loại, số hiệu theo slug, `lastmod` hiện tại và trước đó, `bien_mat`, `da_co_trong_legal` |
| `trang` | Lần tải gần nhất của mỗi văn bản: thời điểm, `lastmod` lúc tải, `meta_hash`, `noi_dung_hash`, số hiệu, `eff_status`, `eff_to`, số đơn vị |
| `don_vi` | Mỗi điều, khoản, điểm của mỗi văn bản: uuid, thứ tự, cấp, nhãn, mã băm nội dung |
| `thay_doi` | Nhật ký: lần đầu, có đổi (kèm danh sách đơn vị thêm/bớt/sửa), biến mất khỏi sitemap |
| `phien` | Mỗi phiên crawl: số request, số trang, số byte, lý do dừng, `ma_dung` |

**Tầng 1: sitemap** (`nap_sitemap`). So với lần trước, chia mỗi URL vào một nhóm:
- **mới**: vào hàng đợi.
- **`lastmod` đổi**: vào hàng đợi.
- **không đổi**: bỏ qua, không tải.
- **biến mất**: chỉ đánh dấu khi đã nạp đủ 12 file (`day_du=True`). Tải một phần thì không đánh dấu.

**Tầng 2: nội dung** (`nap_trang`). Sau khi tải, băm hai thứ rồi so với lần trước:
- `meta_hash`: các trường trong `TRUONG_META`, đã bỏ những trường do tác vụ định kỳ đổi.
- Mã băm từng đơn vị, theo UUID.

Kết quả là một trong ba loại:
- `khong_doi`: chỉ khác token chống bot hoặc ngày cập nhật.
- `co_doi`: kèm `eff_status` cũ → mới và danh sách đơn vị `them`/`bot`/`sua` (ví dụ `["Điều 3 khoản 5"]`).
- `lan_dau`.

Nếu gần hết UUID bị cấp mới (văn bản nhập lại), so theo (cấp, nhãn) thay vì UUID, kết quả có
`"so_theo": "nhan"`, để không báo hàng trăm đơn vị đổi.

**Hàng đợi ưu tiên** (`ke_hoach`):
1. Văn bản đã có trong `legal.db` nhưng chưa có tình trạng hiệu lực. `da-co` khớp theo cách chắc
   nhất có được, ghi vào `url.khop_theo`: `item_id` (id trùng ItemID pháp điển trỏ tới), `doc_num`
   (trang đã tải, docNum có trong `documents.so_hieu`), `slug` (số hiệu trong slug, tối thiểu 3 token).
2. Văn bản hợp nhất mới.
3. Văn bản đã tải mà `lastmod` đổi.
4. Văn bản mới khác.

**Khi build lại:** chỉ tính lại vector và tóm tắt cho đơn vị có trong `thay_doi` từ lần build trước.

**Thử thật trên `sitemap_1.xml`:** 5.000 URL, 4.669 URL có số hiệu trong slug, 811 khớp `legal.db`
(đo khi ngưỡng khớp còn 2 token, cần đo lại).

**Ước lượng:**
- Toàn bộ văn bản trung ương tối đa khoảng 60.000 trang: khoảng 2,5 GB tải về, khoảng 70 giờ.
- Hai nhóm ưu tiên đầu, khoảng 13.000 trang: 2–3 đêm.
- Sau đó mỗi tháng khoảng 5.000–7.000 trang có `lastmod` đổi, tải mất vài giờ.

### 4.4. Luồng một lần cập nhật

```
robots.txt → sitemap.xml → sitemap/1..12.xml          (13 request)
  → nap_sitemap: mới / lastmod đổi / không đổi / biến mất
  → ke_hoach: hàng đợi ưu tiên, cắt theo --toi-da
  → với mỗi URL: GET → lưu html/{id}.html.gz → nap_trang (so mã băm) → parsed/{id}.json
  → (D2) build_db đọc parsed/, chỉ cập nhật văn bản và đơn vị đổi → eval-fts
```

Định dạng `parsed/{id}.json`, đầu vào của D2:

```json
{"id": "127367", "nguon": "vbpl_gov", "url": "https://vbpl.vn/van-ban/chi-tiet/…--127367",
 "meta": {"docNum": "112/2017/NĐ-CP", "effStatus": {"code": "HHL1P", "name": "…"}, "…": "…"},
 "don_vi": [{"uuid": "mo_dau-0", "thu_tu": 0, "cap": "mo_dau", "nhan": "Phần mở đầu", "text": "…",
             "cha": null},
            {"uuid": "…", "thu_tu": 1, "cap": "chuong", "nhan": "Chương I", "text": "…", "cha": null},
            {"uuid": "…", "thu_tu": 2, "cap": "dieu", "nhan": "Điều 1", "text": "Điều 1. Phạm vi …",
             "cha": "<uuid Chương I>"}]}
```

`cap`: `mo_dau` (quốc hiệu, tên, căn cứ), `chuong`, `dieu`, `khoan`, `diem`, `noi_dung`, `phu_luc`
(bảng giữa điều, cha là đơn vị trước; phần chữ ký "Phần cuối"; mỗi "PHỤ LỤC" một đơn vị).
`mo_dau`, `phu_luc` không có UUID trên vbpl.vn: uuid là `mo_dau-0`, `phu_luc-N` theo thứ tự.

### D1. Crawler chính thức

- **Tách crawler mẫu thành hai file, giữ nguyên hành vi:** (xong)
  - `crawl/fetch.py`: `Crawler`, các quy tắc, `DungPhien`.
  - `crawl/parse.py`: `tach_trang`, `tach_don_vi`, ghi `parsed/`.
  - `doi_chieu_vbpl.py` chỉ còn lo trạng thái và đối chiếu.
- **Thêm:**
  - Bảng, phụ lục nằm ngoài `prov-*` gom thành một đơn vị `phu_luc`.
  - Đơn vị có thêm trường `cha` (uuid đơn vị cha).
  - So theo nhãn khi UUID đổi gần hết.
  - Lệnh `da-co` dùng `docNum` của trang đã tải nếu có, thay cho số hiệu đoán từ slug.
- **Các lệnh `make`:** `crawl-sitemap`, `crawl` (`TOI_DA`), `crawl-thong-ke`, `cap-nhat`.
  `.env.example` thêm `CRAWL_CONTACT=`.
- **Kiểm tra ghép nối:** id số trên vbpl.vn có trùng `ItemID` mà ghi chú nguồn của pháp điển trỏ tới
  không? Viết script đếm tỷ lệ trùng trên `legal.db` và ghi kết quả vào PR. Nếu trùng thì dùng id để
  nối trong D2.
  - Đo sơ bộ (offline, 07/12/2026): cột `source_links` của parquet pháp điển (build_db đang bỏ) có
    link `vbpl.vn/TW/Pages/vbpq-toanvan.aspx?ItemID=…#Chuong_I_Dieu_1` ở 64.724/65.967 điều, trỏ
    tới 4.592 văn bản. Với `sitemap_1.xml`: 546 id số trùng ItemID, 543 có số hiệu khớp slug. Gần
    như chắc id số = ItemID; cần đo lại trên đủ 12 sitemap.
- **Xong khi:**
  - Toàn bộ test `test_fetch.py` (trước là `test_vi_du_crawl.py`) và `test_doi_chieu_vbpl.py` qua.
    (xong)
  - Chủ dự án chạy thật `make crawl TOI_DA=200` trong khung giờ: 0 lỗi tách. Mô tả PR ghi số trang,
    thời gian, dung lượng và lý do dừng.

### D2. Nạp vào legal.db

- **`build_db.py`:**
  - Đọc `data/crawl/vbpl/parsed/` khi `[build.vbpl_gov] bat = true`.
  - Không có thư mục đó thì build như cũ.
- **`documents` thêm cột:** `nguon` (`vbpl_gov` | `tvpl`), `vbpl_id`, `ngay_het_hieu_luc`,
  `ma_tinh_trang` (mã `effStatus`), `url_vbpl`. Ghi tiếp `tinh_trang` bằng tên trạng thái.
  - **Khớp `so_hieu_khoa`** (hoặc `ItemID` nếu D1 xác nhận dùng được): cập nhật bản ghi cũ, **giữ
    nguyên `id`** để cạnh không đổi. Thay ngày, tình trạng, toàn văn, liên kết bằng bản vbpl.vn.
  - **Không khớp:** thêm văn bản mới, id `vbpl:<id>`.
  - Toàn văn dựng thành markdown từ `don_vi`: Điều là tiêu đề; khoản, điểm là đoạn.
- **`engine/graph.py` `is_stale`** dùng `ma_tinh_trang`:
  - `HHL`, `TNHL`: mức `manh`.
  - `HHL1P`, `TNGHL1P`: mức `yeu` (chưa biết phần nào hết hiệu lực).
  - `CHL`: không gắn cờ chỉ vì tình trạng.
  - Giữ các quy tắc cạnh hiện có.
- **Chế độ công khai:**
  - Văn bản `nguon = vbpl_gov`: mở lại toàn văn và `mo_van_ban_goc`, kèm dòng nguồn.
  - Văn bản thuvienphapluat: vẫn chặn toàn văn.
  - Danh sách tool đổi, nên chạy eval-quick với `config.public.toml`.
- **Báo cáo build thêm:**
  - Số văn bản theo nguồn.
  - Tỷ lệ văn bản pháp điển trỏ tới có `ma_tinh_trang`.
  - Số văn bản và đơn vị đổi so với lần build trước.
- **Xong khi:**
  - Ít nhất 90% văn bản pháp điển trỏ tới có `ma_tinh_trang`.
  - `make eval-fts` không tụt.
  - `make eval-quick`, cả cấu hình thường lẫn công khai, không tụt quá `[eval.dung_sai]`; ghi riêng
    nhóm `loi_thoi`.

### D3 (tùy chọn). Dùng dữ liệu theo khoản, điểm

- `doc_van_ban` trả kèm UUID khoản, điểm; trích dẫn tới khoản, điểm của văn bản gốc. Vẫn kiểm trích
  dẫn bằng code.
- Trang "Thay đổi gần đây" lấy từ `thay_doi`: văn bản mới, văn bản đổi tình trạng, khoản bị sửa.
- Quan hệ giữa văn bản qua `/api/`: chỉ dùng khi Bộ Tư pháp đồng ý bằng văn bản.

## Đã xong

- **Giai đoạn 1** (demo localhost; còn thiếu video demo):
  - Agent 11 tool, graph, FTS5 kèm xếp lại theo bge-m3, đọc kèm 3 kết quả đầu.
  - Bộ eval 300 câu: giữ 214, chủ dự án đã kiểm lại (`eval/datasets/DUYET.md`).
  - Baseline eval-quick (`eval/reports/baseline-agent-quick.json`): R@20 0,637, precision 0,629, hành
    vi 0,933, ý chính 0,643, p95 9,3 s.
  - Dung sai hồi quy trong `[eval.dung_sai]`.
  - Model chấm Qwen khớp 81% số ý với bộ đối chiếu 50 câu, chấm dễ hơn khoảng 0,1.
- **Giai đoạn 2** (công khai 0 đ):
  - `config.public.toml`: giới hạn 3 câu/phút và 20 câu/ngày theo IP, ngân sách ngày; toàn văn
    thuvienphapluat trả 403; ẩn `/docs`.
  - Postgres cho dữ liệu người dùng (`engine/userstore.py`, cổng 5433), phản hồi 👍/👎,
    `/quan-tri` (404 khi đi qua Funnel), `make phan-hoi-eval`.
  - Tailscale Funnel (`docs/trien_khai.md`). Mạng compose cố định 172.30.77.0/24, gateway nằm trong
    `proxy_tin_cay`. Có chế độ JSON `?stream=0` dự phòng cho SSE.
- **Giai đoạn 3** (trải nghiệm, PR #12–#18):
  - Mỗi hội thoại có mã phiên riêng và xóa được. `GET /api/luot` đếm lượt.
  - Câu trả lời dạng bảng, prompt `he_thong_v3` là mặc định.
  - Giao diện mới; đăng nhập quản trị bằng form, cookie ký HMAC.
  - Tách từ pyvi và cross-encoder đều không áp dụng (`docs/bao_cao_ky_thuat.md`).
- **Vận hành:** từ 03/12/2026 bản công khai chạy trên laptop (`make public` với `ollama-cpu`, vì
  Docker chưa có runtime NVIDIA).

## Tiến độ

- [ ] Giai đoạn 4: crawl vbpl.vn
  - [x] Khảo sát trang, sitemap, `robots.txt`; công cụ đối chiếu, crawler mẫu, fixture và test.
  - [ ] D1: crawler chính thức (code và test xong; chờ chạy thật `make crawl TOI_DA=200`)
  - [ ] D2: nạp vào legal.db
  - [ ] D3 (tùy chọn): dữ liệu theo khoản, điểm
- Còn mở từ các giai đoạn trước:
  - [ ] Video demo (cổng G4).
  - [ ] Đo lại baseline eval-quick khi độ trễ Gemini ổn định (p95 hiện gấp khoảng 3 lần 30/11).
  - [ ] (Tùy chọn) Trang giới thiệu tĩnh trên GitHub Pages, sau khi có video demo.
