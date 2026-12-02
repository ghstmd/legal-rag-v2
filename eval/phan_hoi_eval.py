"""Xuất phản hồi báo sai thành ứng viên câu eval để người duyệt.

    uv run python -m eval.phan_hoi_eval      # hoặc: make phan-hoi-eval

Lấy các phản hồi có `trang_thai = da_xem` và `dung = false` (đã được xem ở /quan-tri), ghi vào
`eval/cache/ung_vien_tu_phan_hoi.jsonl` theo định dạng của `eval/datasets`, với `"duyet": null`.

Không bao giờ ghi vào `eval/datasets/`. Người duyệt phải: ẩn danh câu hỏi (bỏ tên, số giấy tờ, địa
chỉ, hoàn cảnh riêng), điền điều vàng (`dieu_ids`), ý chính và hành vi đúng, đặt `duyet`, đánh số
`id` mới, rồi mới chép sang `eval/datasets/` và đổi phản hồi sang `dua_vao_eval` ở /quan-tri. Phần
`_tham_khao` chỉ để người duyệt xem, phải xóa trước khi chép.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

from engine.userstore import UserStore

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "eval" / "cache" / "ung_vien_tu_phan_hoi.jsonl"


def candidate(f: dict[str, Any]) -> dict[str, Any]:
    ans = f.get("tra_loi") or {}
    rows = (ans.get("bang") or {}).get("hang") or []
    cited = [c for y in [*(ans.get("y") or []), *rows] for c in y.get("trich_dan") or []]
    return {
        "id": f"ph{f['id']:05d}",
        "nhom": "tu_phan_hoi",
        "cau_hoi": f["cau_hoi"],
        "trich_dan_vang": [],
        "dieu_ids": [],
        "y_chinh": [],
        "hanh_vi": None,
        "nguon": {
            "bo": "phan_hoi",
            "phan_hoi_id": f["id"],
            "cau_hoi_id": f["cau_hoi_id"],
            "ly_do": f["ly_do"],
        },
        "duyet": None,
        "_tham_khao": {
            "ghi_chu_nguoi_dung": f["ghi_chu"],
            "dieu_bi_bao_sai": f["dieu_id"],
            "tra_loi_cu": ans.get("markdown"),
            "dieu_da_trich": list(dict.fromkeys(cited)),
            "model": f["model"],
            "prompt": f["prompt"],
        },
    }


def export(users: UserStore, out: Path = OUT) -> int:
    """Ghi đè file ứng viên, trả về số dòng."""
    rows = [candidate(f) for f in users.export_candidates()]
    out.parent.mkdir(parents=True, exist_ok=True)
    with out.open("w", encoding="utf-8") as fh:
        for r in rows:
            fh.write(json.dumps(r, ensure_ascii=False) + "\n")
    return len(rows)


def main() -> int:
    from agent.llm import load_dotenv
    from agent.loop import load_config
    from engine.userstore import open_user_store

    load_dotenv()
    users = open_user_store(load_config())
    try:
        n = export(users)
    finally:
        users.close()
    print(f"{n} ứng viên → {OUT.relative_to(ROOT)} (chưa duyệt; không tự thêm vào eval/datasets)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
