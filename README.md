# Legal RAG v2

Trợ lý hỏi đáp pháp luật tiếng Việt, chạy trên localhost. Agent tự chọn tool để tra Bộ pháp điển
và trả lời có trích dẫn tới từng Điều. Bối cảnh và ràng buộc: xem `CLAUDE.md`.

## Cài đặt

Cần [uv](https://docs.astral.sh/uv/) (uv tự tải Python 3.12 nếu máy chưa có).

```bash
make setup
cp .env.example .env   # điền khóa nếu cần
make test
```

## Dữ liệu

`make ingest` tải parquet từ Hugging Face theo đúng revision ghim trong `config.toml`
vào `data/hf/<revision>/<bảng>/`, kèm `_manifest.json`. Chỉ tải các cột khai trong config,
không tải config `embeddings` và luôn bỏ cột có tên chứa `embedding`.
Sau khi tải, lệnh in schema và 3 dòng mẫu của mỗi bảng.

`make ingest-resolve` in SHA mới nhất của từng bộ để so với bản đang ghim.
