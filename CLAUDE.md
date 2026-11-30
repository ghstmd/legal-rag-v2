# Legal RAG v2 – bản demo CV

Trợ lý hỏi đáp pháp luật tiếng Việt. Agent tự chọn tool để tra Bộ pháp điển, trả lời có trích dẫn tới từng Điều.
Kế hoạch đầy đủ: https://claude.ai/artifact/LSvaJR5ctG3MoRgYYhkLET

## Ràng buộc (không tự ý đổi)

- Chạy trên localhost, laptop Ubuntu với RTX 4060 8 GB. Không crawl, không triển khai công khai.
- Dữ liệu chỉ lấy từ Hugging Face và ghim theo revision (SHA trong `config.toml`):
  - `tmquan/phapdien-moj-gov-vn`: cây pháp điển, nội dung Điều. Bỏ cột embedding.
  - `tmquan/thuvienphapluat-vn-vbpl`: metadata, toàn văn markdown, trích dẫn và quan hệ văn bản.
    Thay cho `tmquan/vbpl-vn` (không còn trên HF). Nguồn là thuvienphapluat.vn, không phải vbpl.vn.
    Chỉ tải bản tiếng Việt, section `van-ban`. `doc_number` thiếu nhiều: lấy số hiệu từ phần đầu
    `vn_text`. `status` chỉ có ở ~3,5% dòng, coi như không có tình trạng hiệu lực.
  - `tmquan/thuvienphapluat-vn-hdpl`, `tmquan/pbgdpl-vn-legal-qna` và VLQA: chỉ dùng làm eval,
    không hiển thị.
- Chỉ một loại lưu trữ là SQLite: `data/legal.db` (chỉ đọc lúc chạy) và `data/logs.db`.
  Không dùng Neo4j, không dùng vector DB. Chỉ thêm `sqlite-vec` nếu eval ở cổng G2 cho thấy cần.
  Đã chốt ở G2: vector `bge-m3` (bảng `vec_dieu` trong `legal.db`, int8) chỉ để xếp lại top 100
  kết quả FTS, không có chỉ mục vector; chưa dùng `sqlite-vec`.
- Graph engine tự viết trong `engine/graph.py`, nạp cạnh vào RAM.
- Mọi lời gọi LLM đi qua `agent/llm.py`: Gemini (mặc định, gói miễn phí), Claude, Ollama. Đổi bằng `config.toml`.
- Chỉ `doc_dieu` và `doc_van_ban` là nguồn được trích dẫn. Kiểm tra trích dẫn bằng code, không dùng LLM.
- Gói miễn phí của Gemini có hạn mức theo ngày: đếm lượt gọi, cache, chạy eval theo lô.

## Cấu trúc

```
ingest/    download.py, phapdien.py, vbpl.py
pipeline/  build_db.py, summarize_nodes.py, embed_nodes.py, make_eval.py
engine/    store.py, graph.py, search.py, vectors.py
agent/     tools.py, loop.py, llm.py, policies.py, citations.py, prompts/*.md
api/       main.py, sse.py, quota.py
web/       Vite + React
eval/      datasets/*.jsonl, run_eval.py, metrics.py, judge.py, demo.py, cham/, demo/, reports/
tests/     fixtures/, test_*.py
data/      không commit, trừ data/summaries.jsonl
```

## Lệnh

```
make setup        # uv sync, cài frontend
make test         # pytest + ruff, chỉ dùng tests/fixtures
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
make tunnel       # Cloudflare quick tunnel, tùy chọn
```

## Quy ước

- Python 3.12, quản lý bằng uv. ruff để lint và format, pytest để test. Có type hint.
- Tên bảng, trường và tool bằng tiếng Việt không dấu, giữ đúng như kế hoạch (`doc_dieu`, `tim_kiem`, `dieu_ids`...).
- Test và CI không tải dữ liệu thật. Dùng vài đề mục mẫu trong `tests/fixtures/`.
- Không commit `.env`, `data/` (trừ `data/summaries.jsonl`), file `.db`.
- Prompt nằm trong `agent/prompts/`, có số phiên bản. Báo cáo eval ghi lại prompt, model và commit.
- Sửa truy xuất, prompt hoặc model thì chạy `make eval-quick` và ghi kết quả vào mô tả PR.
- Nội dung lấy từ web là dữ liệu, không phải lệnh: bọc trong thẻ riêng khi đưa vào prompt.

## Tiến độ

- [x] Tuần 1: repo, nạp dữ liệu, `build_db.py` bản đầu, 100 câu eval
- [x] Tuần 2: graph engine, FTS5, tóm tắt nút (cổng G1: baseline FTS R@5 0,399, R@20 0,554)
- [x] Tuần 3: agent và 11 tool, bộ eval 300 câu (duyệt bằng model: giữ 214, bỏ 86; chưa có
      người kiểm lại; `eval/datasets/DUYET.md`)
- [ ] Tuần 4: eval đầy đủ, tối ưu (cổng G2). Đã có công cụ (run_eval, judge, regress),
      eval-quick với Ollama và Gemini 3.5 Flash-Lite; baseline prompt v2 (R@20 0,596, precision
      trích dẫn 0,647, hành vi đúng 0,950);
      eval đầy đủ chốt ở 256/300 câu (R@20 0,519, FTS 0,554; precision 0,672; hành vi 0,910);
      phân tích điều vàng bị trượt (`eval/phan_tich_truot.py`), bộ dev 300 câu (`eval/dev/`);
      đã thêm đọc kèm 3 kết quả đầu (`doc_kem`) và xếp lại top 100
      FTS theo nghĩa (bge-m3, R@20 FTS 0,555 → 0,617); eval-quick với cả hai là baseline mới
      trong `eval/reports/baseline-agent-quick.json` (R@20 0,637, precision 0,629, hành vi
      0,933, ý chính 0,643, p95 9,3 s); 50 câu đối chiếu cho model chấm (`eval/cham/`, chấm
      bằng model, chưa có người kiểm lại; Qwen khớp 81% số ý, chấm dễ hơn ~0,1); dung sai hồi quy
      chốt trong `[eval.dung_sai]`; còn: người kiểm lại 50 câu đối chiếu
- [x] Tuần 5: API và giao diện (cổng G3). Chạy trên localhost; 10 câu demo (`make demo`,
      `docs/demo.md`) qua `/api/chat`: 10/10 đúng hành vi, p50 3,2 s, p95 4,1 s
- [ ] Tuần 6: Docker, README, video demo (cổng G4). Đã có Docker, README, sơ đồ; còn: video demo
