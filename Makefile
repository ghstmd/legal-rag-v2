.PHONY: setup web test lint format ingest ingest-resolve inspect build summarize embed eval-data eval-fts eval-quick eval report demo serve tunnel pg migrate don-du-lieu phan-hoi-eval public funnel funnel-tat crawl-sitemap crawl crawl-thong-ke cap-nhat

UV ?= uv

setup:
	$(UV) sync
	@if command -v npm >/dev/null; then $(MAKE) web; else echo "chưa có npm: bỏ qua frontend (xem README)"; fi

# Build giao diện vào web/dist (FastAPI phục vụ thư mục này).
web:
	cd web && npm ci && npm run build

test:
	$(UV) run ruff check .
	$(UV) run ruff format --check .
	$(UV) run pytest

lint:
	$(UV) run ruff check .

format:
	$(UV) run ruff format .
	$(UV) run ruff check --fix .

# Tải parquet HF (đúng revision ghim trong config.toml) vào data/hf/<revision>/,
# rồi in schema và 3 dòng mẫu mỗi bảng.
# Bộ nào lỗi thì vẫn tải tiếp bộ khác và vẫn in schema; mã thoát báo lỗi ở cuối.
ingest:
	@$(UV) run python -m ingest.download; s=$$?; \
	$(UV) run python -m ingest.download --inspect; exit $$s

# In SHA mới nhất của từng bộ để cập nhật revision trong config.toml. Không tải gì.
ingest-resolve:
	$(UV) run python -m ingest.download --resolve

inspect:
	$(UV) run python -m ingest.download --inspect

# Dựng data/legal.db từ parquet đã tải (pháp điển và vbpl), ghi báo cáo
# eval/reports/build-<ngày>.json. Mất khoảng 3 phút: phải đọc toàn bộ 413 nghìn văn bản vbpl
# hai lượt. Kiểm tra trong config.toml [build.*]; không đạt thì giữ DB cũ.
# Chỉ dựng cây pháp điển: uv run python -m pipeline.build_db --no-vbpl
build:
	$(UV) run python -m pipeline.build_db

# Sinh 100 câu eval từ hdpl vào eval/datasets/hdpl_v0.jsonl (cần data/legal.db).
# File duyệt tay ghi vào eval/cache/ (không commit). Đặt "duyet": true/false cho từng câu.
eval-data:
	$(UV) run python -m pipeline.make_eval

# Tóm tắt đề mục và chương bằng Ollama (GPU), ghi data/summaries.jsonl, ghi tiếp được.
# Xong thì chạy lại `make build` để nạp vào legal.db.
summarize:
	$(UV) run python -m pipeline.summarize_nodes

# Vector bge-m3 cho mọi điều vào legal.db (Ollama, GPU, ~14 phút lần đầu; có bộ đệm, ghi tiếp được).
embed:
	$(UV) run python -m pipeline.embed_nodes

# Eval chỉ truy xuất FTS, không tốn lượt LLM.
eval-fts:
	$(UV) run python -m eval.run_eval --che-do fts
	$(UV) run python -m eval.report_page

# Eval rút gọn 60 câu bằng agent (chạy trước mỗi lần merge). Ghi tiếp được nếu hết lượt.
eval-quick:
	$(UV) run python -m eval.run_eval --che-do agent --quick
	$(UV) run python -m eval.report_page

# Eval đầy đủ 300 câu, theo lô 60 câu mỗi lần chạy (gói miễn phí có hạn mức theo ngày).
# Chạy lại cho tới khi báo cáo được ghi.
eval:
	$(UV) run python -m eval.run_eval --che-do agent --lo 60
	$(UV) run python -m eval.report_page

report:
	$(UV) run python -m eval.report_page

# 10 câu demo qua API đang chạy (make serve ở terminal khác): kiểm tra hành vi, đo p50/p95.
demo:
	$(UV) run python -m eval.demo

# API và giao diện ở http://localhost:8000
serve:
	$(UV) run uvicorn api.main:app --host 127.0.0.1 --port 8000

# Link tạm ra Internet (Cloudflare quick tunnel). Nên đặt API_USER, API_PASS trong .env trước.
tunnel:
	@command -v cloudflared >/dev/null || { echo "chưa cài cloudflared"; exit 1; }
	cloudflared tunnel --url http://localhost:8000

# Postgres cho dữ liệu người dùng (cần PG_PASSWORD trong .env), cổng PG_PORT (mặc định 5433) trên
# 127.0.0.1. Không bật thì server dùng data/user.db.
pg:
	docker compose up -d --wait postgres

# Áp dụng db/migrations vào Postgres ở USER_DB_URL.
migrate:
	$(UV) run python -m db.migrate

# Xóa câu hỏi quá hạn lưu ([user_db] han_luu_ngay). Server cũng tự làm lúc khởi động và mỗi 6 giờ.
don-du-lieu:
	$(UV) run python -m db.don_du_lieu

# Phản hồi báo sai đã xem ở /quan-tri → eval/cache/ung_vien_tu_phan_hoi.jsonl ("duyet": null).
# Không tự thêm vào eval/datasets: người duyệt ẩn danh và điền điều vàng trước.
phan-hoi-eval:
	$(UV) run python -m eval.phan_hoi_eval

# Bản công khai: app (CONFIG=config.public.toml), Postgres và Ollama. Máy chủ chỉ có CPU thì dùng
# Ollama CPU (mặc định); có GPU NVIDIA thì: make public OLLAMA_PROFILE=ollama. Cần data/legal.db
# chép từ laptop và .env (docs/trien_khai.md). App tự áp dụng migration khi khởi động.
OLLAMA_PROFILE ?= ollama-cpu
public:
	@test -f data/legal.db || { echo "chưa có data/legal.db: chép từ laptop (docs/trien_khai.md)"; exit 1; }
	CONFIG=config.public.toml docker compose --profile $(OLLAMA_PROFILE) up -d --build --wait
	docker compose exec $(OLLAMA_PROFILE) ollama pull bge-m3
	@curl -s localhost:8000/health | python3 -c "import json,sys; h=json.load(sys.stdin); print('cong_khai', h['cong_khai'], '| luu', h['luu_nguoi_dung'], '| llm', h['llm_san_sang'])"

# Mở cổng 443 của Tailscale Funnel (https://<máy>.<tailnet>.ts.net) tới app ở cổng 8000.
funnel:
	@command -v tailscale >/dev/null || { echo "chưa cài tailscale (docs/trien_khai.md)"; exit 1; }
	tailscale funnel --bg 8000
	tailscale funnel status

# Tắt Funnel (app vẫn chạy trên máy).
funnel-tat:
	tailscale funnel --https=443 off

# Giai đoạn 4: crawl vbpl.vn (CLAUDE.md mục 4.2). Chỉ chạy tay trên laptop, trong 22:00–06:00 giờ
# Việt Nam, cần CRAWL_CONTACT trong .env. Không đưa vào lịch tự động hay CI.
# Thử ngoài khung giờ: make crawl NGOAI_GIO=1 TOI_DA=20. Bị chặn (403, 429, captcha) thì dừng cả
# đêm: không thử cách khác, xem lý do bằng make crawl-thong-ke.
TOI_DA ?= 2000
CRAWL_THEM = $(if $(NGOAI_GIO),--ngoai-gio,)

# robots.txt + 12 sitemap trung ương (13 request), in số URL mới / lastmod đổi / biến mất, rồi đánh
# dấu văn bản đã có trong legal.db (theo ItemID pháp điển, docNum, số hiệu trong slug).
crawl-sitemap:
	$(UV) run python -m crawl sitemap $(CRAWL_THEM)

# Tải tối đa TOI_DA trang theo hàng đợi ưu tiên, ghi data/crawl/vbpl/{html,parsed}/.
crawl:
	$(UV) run python -m crawl crawl --toi-da $(TOI_DA) $(CRAWL_THEM)

# Đã tải, còn chờ, thay đổi gần đây, các phiên và lý do dừng. Không gửi request.
crawl-thong-ke:
	$(UV) run python -m crawl thong-ke

# Một lần cập nhật, chạy tay khi bật laptop buổi tối.
cap-nhat: crawl-sitemap crawl build eval-fts
