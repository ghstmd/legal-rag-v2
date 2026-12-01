"""Xóa câu hỏi quá hạn lưu (`[user_db] han_luu_ngay`, mặc định 90 ngày).

    uv run python -m db.don_du_lieu      # hoặc: make don-du-lieu

Server cũng tự chạy việc này lúc khởi động và mỗi 6 giờ. Xem `UserStore.purge` để biết phần nào
được giữ lại.
"""

from __future__ import annotations

import sys


def main() -> int:
    from agent.llm import load_dotenv
    from agent.loop import load_config
    from engine.userstore import open_user_store

    load_dotenv()
    cfg = load_config()
    days = int(cfg.get("user_db", {}).get("han_luu_ngay", 90))
    users = open_user_store(cfg)
    try:
        res = users.purge(days)
    finally:
        users.close()
    print(f"{users.kind}, hạn lưu {days} ngày: " + ", ".join(f"{k} {v}" for k, v in res.items()))
    return 0


if __name__ == "__main__":
    sys.exit(main())
