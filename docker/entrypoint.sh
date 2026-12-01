#!/bin/sh
set -e
# Lần đầu: tải parquet đúng revision ghim trong config.toml rồi dựng legal.db (vài phút).
if [ ! -f data/legal.db ]; then
  echo "chưa có data/legal.db: tải dữ liệu từ Hugging Face và dựng DB"
  python -m ingest.download
  python -m pipeline.build_db
fi
# Có Postgres (USER_DB_URL) thì áp dụng migration còn thiếu trước khi chạy server.
if [ -n "$USER_DB_URL" ]; then
  python -m db.migrate
fi
exec uvicorn api.main:app --host 0.0.0.0 --port 8000
