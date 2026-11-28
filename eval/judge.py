"""Model chấm ý chính: khác model trả lời, prompt cố định, temperature 0. Mặc định chạy local
(Ollama) để không tốn lượt gói miễn phí.

    python -m eval.judge mau --run eval/cache/run-x.jsonl --n 50   # tạo mẫu để chấm tay
    python -m eval.judge dong-y --run eval/cache/run-x.jsonl       # đo mức đồng ý với chấm tay

Chấm tay ghi vào eval/cham_tay/cham_tay.jsonl, mỗi dòng {"id", "diem_tay": 0–1, "ghi_chu"}.
Mức đồng ý thấp thì dùng Gemini hoặc Claude riêng cho phần chấm ([llm] cham_provider).
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

from agent.citations import _extract_json
from agent.llm import LLMError, get_llm

ROOT = Path(__file__).resolve().parent.parent
PROMPT = ROOT / "agent" / "prompts" / "cham_v1.md"
HUMAN = ROOT / "eval" / "cham_tay" / "cham_tay.jsonl"


def judge_one(llm: Any, question: str, answer: str, points: list[str]) -> dict[str, Any] | None:
    """Điểm = tỷ lệ ý chính đạt. None nếu model trả sai dạng."""
    listed = "\n".join(f"{i}. {p}" for i, p in enumerate(points, 1))
    user = (
        f"<cau_hoi>{question}</cau_hoi>\n<y_chinh>\n{listed}\n</y_chinh>\n"
        f"<cau_tra_loi>\n{answer}\n</cau_tra_loi>"
    )
    try:
        r = llm.call(
            [
                {"role": "system", "content": PROMPT.read_text(encoding="utf-8")},
                {"role": "user", "content": user},
            ],
            json_mode=True,
            max_tokens=512,
        )
    except LLMError:
        return None
    obj = _extract_json(r.text)
    if (
        not isinstance(obj, dict)
        or not isinstance(obj.get("dat"), list)
        or len(obj["dat"]) != len(points)
    ):
        return None
    marks = [bool(x) for x in obj["dat"]]
    return {"diem": sum(marks) / len(marks), "dat": marks, "giai_thich": obj.get("giai_thich")}


def judge_results(
    cfg: dict[str, Any],
    questions: list[dict[str, Any]],
    results: dict[str, dict[str, Any]],
    logs: Any,
) -> int:
    """Chấm các câu trả lời có y_chinh, ghi điểm vào results[id]["_cham"]. Trả số câu đã chấm."""
    llm = get_llm(cfg, "cham", logs=logs, cache=True)
    n = 0
    for q in questions:
        res = results.get(q["id"])
        if (
            not res
            or not q.get("y_chinh")
            or q.get("hanh_vi") != "tra_loi"
            or res.get("loai") != "tra_loi"
        ):
            continue
        j = judge_one(llm, q["cau_hoi"], res.get("markdown") or "", q["y_chinh"])
        if j is not None:
            res["_cham"] = j["diem"]
            n += 1
    return n


def agreement(
    human: dict[str, float], machine: dict[str, float], tol: float = 0.25
) -> dict[str, Any]:
    """Mức đồng ý: tỷ lệ câu mà |điểm máy - điểm tay| <= tol, và sai lệch trung bình."""
    common = sorted(set(human) & set(machine))
    if not common:
        return {"so_cau": 0}
    diffs = [abs(human[i] - machine[i]) for i in common]
    return {
        "so_cau": len(common),
        "dong_y": round(sum(d <= tol for d in diffs) / len(diffs), 4),
        "sai_lech_tb": round(sum(diffs) / len(diffs), 4),
    }


def _load_run(path: Path) -> dict[str, dict[str, Any]]:
    out = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        if line.strip():
            r = json.loads(line)
            out[r["id"]] = r["ket_qua"]
    return out


def main(argv: list[str] | None = None) -> int:
    from agent.loop import load_config
    from engine.store import LogStore
    from eval.run_eval import load_datasets

    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawTextHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    m = sub.add_parser("mau", help="tạo mẫu chấm tay")
    m.add_argument("--run", type=Path, required=True)
    m.add_argument("--n", type=int, default=50)
    m.add_argument("--out", type=Path, default=ROOT / "eval" / "cache" / "cham_tay_mau.jsonl")
    d = sub.add_parser("dong-y", help="mức đồng ý giữa model chấm và chấm tay")
    d.add_argument("--run", type=Path, required=True)
    d.add_argument("--cham-tay", type=Path, default=HUMAN)
    args = ap.parse_args(argv)

    questions = {q["id"]: q for q in load_datasets()}
    results = _load_run(args.run)
    if args.cmd == "mau":
        picked = [
            i
            for i in sorted(results)
            if questions.get(i, {}).get("y_chinh") and results[i].get("loai") == "tra_loi"
        ][: args.n]
        rows = [
            {
                "id": i,
                "cau_hoi": questions[i]["cau_hoi"],
                "y_chinh": questions[i]["y_chinh"],
                "cau_tra_loi": results[i].get("markdown"),
                "diem_tay": None,
                "ghi_chu": "",
            }
            for i in picked
        ]
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(
            "".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows), encoding="utf-8"
        )
        print(f"ghi {len(rows)} câu: {args.out}. Điền diem_tay (0–1) rồi chép vào {HUMAN}.")
        return 0

    if not args.cham_tay.exists():
        print(f"chưa có {args.cham_tay}; tạo bằng lệnh `mau` rồi chấm tay", file=sys.stderr)
        return 2
    human = {}
    for line in args.cham_tay.read_text(encoding="utf-8").splitlines():
        if line.strip():
            r = json.loads(line)
            if r.get("diem_tay") is not None:
                human[r["id"]] = float(r["diem_tay"])
    cfg = load_config()
    logs = LogStore(ROOT / cfg.get("paths", {}).get("logs_db", "data/logs.db"))
    qs = [questions[i] for i in human if i in questions]
    judge_results(cfg, qs, results, logs)
    machine = {i: results[i]["_cham"] for i in human if results.get(i, {}).get("_cham") is not None}
    print(json.dumps(agreement(human, machine), ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
