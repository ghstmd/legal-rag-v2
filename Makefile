.PHONY: setup test lint format ingest ingest-resolve inspect build eval-data

UV ?= uv

setup:
	$(UV) sync
	@if [ -f web/package.json ]; then cd web && npm install; else echo "web/: chưa có package.json, bỏ qua frontend"; fi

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
