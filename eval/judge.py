"""Model chấm ý chính: khác model trả lời, prompt cố định, temperature 0. Mặc định chạy local
(Ollama) để không tốn lượt gói miễn phí.

    python -m eval.judge mau --run eval/cache/run-x.jsonl --n 50   # tạo mẫu chấm đối chiếu
    python -m eval.judge dong-y --run eval/cache/run-x.jsonl       # đo mức đồng ý

Bộ chấm đối chiếu (eval/cham/cham_50.jsonl) mỗi dòng có `dat` (đạt từng ý chính), `diem` (tỷ lệ
ý đạt), `nguoi_cham` (`nguoi` hoặc `model_tham_chieu`) và `duyet` (người đã kiểm lại hay chưa).
Mức đồng ý thấp thì dùng Gemini hoặc Claude riêng cho phần chấm ([llm] cham_provider).
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
from pathlib import Path
from typing import Any

from agent.citations import _extract_json
from agent.llm import LLMError, get_llm

ROOT = Path(__file__).resolve().parent.parent
PROMPT = ROOT / "agent" / "prompts" / "cham_v1.md"
REFERENCE = ROOT / "eval" / "cham" / "cham_50.jsonl"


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
            res["_cham_dat"] = j["dat"]
            n += 1
    return n


def agreement(
    ref: dict[str, float],
    machine: dict[str, float],
    tol: float = 0.25,
    ref_marks: dict[str, list[bool]] | None = None,
    machine_marks: dict[str, list[bool]] | None = None,
) -> dict[str, Any]:
    """Mức đồng ý giữa model chấm và bộ đối chiếu: tỷ lệ câu có |chênh điểm| <= tol, chênh trung
    bình, điểm trung bình hai bên; có `*_marks` thì thêm tỷ lệ ý chính chấm giống nhau."""
    common = sorted(set(ref) & set(machine))
    if not common:
        return {"so_cau": 0}
    diffs = [abs(ref[i] - machine[i]) for i in common]
    out: dict[str, Any] = {
        "so_cau": len(common),
        "dong_y": round(sum(d <= tol for d in diffs) / len(diffs), 4),
        "sai_lech_tb": round(sum(diffs) / len(diffs), 4),
        "diem_doi_chieu_tb": round(sum(ref[i] for i in common) / len(common), 4),
        "diem_model_tb": round(sum(machine[i] for i in common) / len(common), 4),
    }
    if ref_marks and machine_marks:
        pairs = [
            (a, b)
            for i in common
            if i in ref_marks and i in machine_marks and len(ref_marks[i]) == len(machine_marks[i])
            for a, b in zip(ref_marks[i], machine_marks[i], strict=True)
        ]
        if pairs:
            out["so_y"] = len(pairs)
            out["dong_y_theo_y"] = round(sum(a == b for a, b in pairs) / len(pairs), 4)
    return out


def pick_sample(candidates: list[str], group: dict[str, str], n: int) -> list[str]:
    """Chọn n câu chia đều theo nhóm (lần lượt từng nhóm), thứ tự trong nhóm theo mã băm của id:
    cố định giữa các lần chạy mà không nghiêng về các id nhỏ."""
    by: dict[str, list[str]] = {}
    for i in sorted(candidates, key=lambda x: hashlib.sha256(x.encode()).hexdigest()):
        by.setdefault(group.get(i, ""), []).append(i)
    picked: list[str] = []
    queues = [by[g] for g in sorted(by)]
    while len(picked) < n and any(queues):
        for qu in queues:
            if qu and len(picked) < n:
                picked.append(qu.pop(0))
    return sorted(picked)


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
    m = sub.add_parser("mau", help="tạo mẫu chấm đối chiếu")
    m.add_argument("--run", type=Path, required=True)
    m.add_argument("--n", type=int, default=50)
    m.add_argument("--out", type=Path, default=ROOT / "eval" / "cache" / "cham_mau.jsonl")
    d = sub.add_parser("dong-y", help="mức đồng ý giữa model chấm và bộ đối chiếu")
    d.add_argument("--run", type=Path, required=True)
    d.add_argument("--cham", type=Path, default=REFERENCE)
    d.add_argument("--chi-da-duyet", action="store_true", help="chỉ các câu có duyet = true")
    args = ap.parse_args(argv)

    questions = {q["id"]: q for q in load_datasets()}
    results = _load_run(args.run)
    if args.cmd == "mau":
        candidates = [
            i
            for i in results
            if questions.get(i, {}).get("y_chinh")
            and questions[i].get("hanh_vi") == "tra_loi"
            and results[i].get("loai") == "tra_loi"
        ]
        group = {i: questions[i]["nhom"] for i in candidates}
        rows = [
            {
                "id": i,
                "nhom": questions[i]["nhom"],
                "cau_hoi": questions[i]["cau_hoi"],
                "y_chinh": questions[i]["y_chinh"],
                "cau_tra_loi": results[i].get("markdown"),
                "dat": None,
                "diem": None,
                "ghi_chu": "",
                "nguoi_cham": None,
                "duyet": None,
            }
            for i in pick_sample(candidates, group, args.n)
        ]
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(
            "".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows), encoding="utf-8"
        )
        print(f"ghi {len(rows)} câu: {args.out}. Điền dat, diem rồi chép vào {REFERENCE}.")
        return 0

    if not args.cham.exists():
        print(f"chưa có {args.cham}; tạo bằng lệnh `mau` rồi chấm", file=sys.stderr)
        return 2
    ref: dict[str, float] = {}
    ref_marks: dict[str, list[bool]] = {}
    for line in args.cham.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        r = json.loads(line)
        diem = r.get("diem", r.get("diem_tay"))
        if diem is None or (args.chi_da_duyet and r.get("duyet") is not True):
            continue
        ref[r["id"]] = float(diem)
        if isinstance(r.get("dat"), list):
            ref_marks[r["id"]] = [bool(x) for x in r["dat"]]
    cfg = load_config()
    logs = LogStore(ROOT / cfg.get("paths", {}).get("logs_db", "data/logs.db"))
    qs = [questions[i] for i in ref if i in questions]
    judge_results(cfg, qs, results, logs)
    done = {i: results[i] for i in ref if results.get(i, {}).get("_cham") is not None}
    machine = {i: r["_cham"] for i, r in done.items()}
    marks = {i: r["_cham_dat"] for i, r in done.items()}
    print(
        json.dumps(
            agreement(ref, machine, ref_marks=ref_marks, machine_marks=marks), ensure_ascii=False
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
