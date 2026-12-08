"""Tách trang văn bản vbpl.vn đã tải: metadata (`initialDoc`) và các đơn vị điều, khoản, điểm.

Không gửi request. Đầu vào là HTML đã lưu (data/crawl/vbpl/html/{id}.html.gz), đầu ra là
data/crawl/vbpl/parsed/{id}.json cho bước build (D2), định dạng ở CLAUDE.md mục 4.4.

Toàn văn nằm trong khối `T` của payload RSC. Mỗi đoạn có cấu trúc là `<p class="prov-…" id=UUID>`.
Phần nằm ngoài các thẻ `prov-*` được gom lại:
  - trước đoạn `prov-*` đầu tiên (quốc hiệu, tên văn bản, căn cứ): một đơn vị `mo_dau`;
  - giữa hai đoạn `prov-*` (bảng trong một điều): một đơn vị `phu_luc`, cha là đơn vị ngay trước;
  - sau đoạn `prov-*` cuối (chữ ký, phụ lục, mẫu biểu): đơn vị `phu_luc`, tách mỗi khi gặp tiêu
    đề "PHỤ LỤC".
Các đơn vị này không có UUID trên vbpl.vn; uuid của chúng là `mo_dau-0`, `phu_luc-1`, … theo thứ tự.
"""

from __future__ import annotations

import gzip
import html as H
import itertools
import json
import re
import unicodedata
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

# Các trường initialDoc do bộ lập lịch của vbpl.vn tự cập nhật hằng ngày: không đưa vào mã băm,
# không ghi ra parsed/.
TRUONG_BO_QUA = {
    "updatedBy",
    "updatedDate",
    "publicDate",
    "viewCount",
    "showViewCount",
    "documentContent",
}
TRUONG_META = (
    "docNum",
    "title",
    "docType",
    "docGroup",
    "issueDate",
    "effFrom",
    "effTo",
    "effStatus",
    "organization",
    "documentIssues",
    "documentMajors",
    "documentFields",
    "isConsolidatedDocument",
    "isEffectAllDocument",
    "applicationNote",
    "status",
)

CAP = {
    "prov-chapter": "chuong",
    "prov-article": "dieu",
    "prov-clause": "khoan",
    "prov-item": "diem",
    "prov-content": "noi_dung",
}
# Cấp trong cây. Cấp không có ở đây (noi_dung, class prov-* lạ) là con của đơn vị đang mở, không
# mở cấp mới.
BAC = {"chuong": 1, "dieu": 2, "khoan": 3, "diem": 4}

_SO = re.compile(r"(Chương [IVXLC]+|Điều \d+[a-zđ]?|\d+[a-zđ]?(?=\.)|[a-zđ](?=\)))")
_PROV = re.compile(r'<(p|div)\s([^>]*class="prov-[^"]+"[^>]*)>(.*?)</\1>', re.S)
_KHOI = re.compile(r"<(?:p|div|table)\b", re.I)
_PHU_LUC = re.compile(r"^PH[ỤU] L[ỤU]C\b", re.I)


@dataclass
class DonVi:
    uuid: str
    thu_tu: int
    cap: str
    nhan: str
    text: str
    cha: str | None = None


def doc_file(path: str | Path) -> str:
    """Đọc file đã lưu: crawler lưu dạng .gz, file khảo sát cũ là text thường."""
    p = Path(path)
    data = p.read_bytes()
    if p.suffix == ".gz" or data[:2] == b"\x1f\x8b":
        data = gzip.decompress(data)
    return data.decode("utf-8")


def chuan_hoa_text(s: str) -> str:
    s = H.unescape(re.sub(r"<[^>]+>", " ", s))
    s = unicodedata.normalize("NFC", s).replace("\xa0", " ")
    return re.sub(r"\s+", " ", s).strip()


def rsc_bytes(raw: str) -> bytes:
    """Ghép các chuỗi `self.__next_f.push([1,"…"])` (payload RSC của Next.js) thành bytes UTF-8."""
    parts = [
        json.loads(f'"{s}"')
        for s in re.findall(r'self\.__next_f\.push\(\[1,"(.*?)"\]\)</script>', raw, flags=re.S)
    ]
    return "".join(parts).encode("utf-8")


def tach_trang(raw: str) -> tuple[dict[str, Any], list[DonVi], str]:
    """(initialDoc, các đơn vị, HTML toàn văn). Không có initialDoc thì ValueError."""
    b = rsc_bytes(raw)
    i = b.find(b'"initialDoc":')
    if i < 0:
        raise ValueError("không thấy initialDoc (trang lỗi, bị chặn hoặc đổi cấu trúc)")
    doc, _ = json.JSONDecoder().raw_decode(b[i + len(b'"initialDoc":') :].decode("utf-8"))
    if not isinstance(doc, dict):
        raise ValueError("initialDoc không phải object")
    ref = (doc.get("documentContent") or {}).get("content") or ""
    noi_dung = ""
    if isinstance(ref, str) and ref.startswith("$"):
        m = re.search(rb"(?:^|\n)" + re.escape(ref[1:].encode()) + rb":T([0-9a-f]+),", b)
        if m:
            n = int(m.group(1), 16)  # độ dài khối T tính theo byte UTF-8, không theo ký tự
            noi_dung = b[m.end() : m.end() + n].decode("utf-8", errors="replace")
    elif isinstance(ref, str):
        noi_dung = ref
    return doc, tach_don_vi(noi_dung), noi_dung


def _cat_phu_luc(html: str) -> list[str]:
    """Cắt một đoạn HTML ngoài prov-* tại các khối mở đầu bằng tiêu đề "PHỤ LỤC"."""
    moc = [0]
    for m in _KHOI.finditer(html):
        if m.start() and _PHU_LUC.match(chuan_hoa_text(html[m.start() : m.start() + 400])):
            moc.append(m.start())
    moc.append(len(html))
    return [html[a:b] for a, b in itertools.pairwise(moc) if b > a]


def _tieu_de(html: str) -> str:
    """Tiêu đề phụ lục: khối đầu tiên có chữ ("PHỤ LỤC I"), cộng khối sau nếu đó là tên phụ lục.

    Tên phụ lục thường nằm ở dòng riêng ("PHỤ LỤC" / "TỔNG HỢP CÁC MẪU BIỂU"); dòng "(Ban hành kèm
    theo …)" thì không lấy.
    """
    khoi = (
        t
        for m in re.finditer(r"<(p|div|h\d)\b[^>]*>(.*?)</\1>", html, re.S | re.I)
        if (t := chuan_hoa_text(m.group(2)))
    )
    dau = next(khoi, "") or chuan_hoa_text(html)
    if re.fullmatch(r"PH[ỤU] L[ỤU]C(?: [IVXLC\d]+)?", dau, re.I):
        sau = next(khoi, "").split("(")[0].strip()
        if sau and len(sau) <= 120:
            return f"{dau} {sau}"
    return dau


def tach_don_vi(noi_dung: str) -> list[DonVi]:
    """Các đoạn `prov-*` thành đơn vị chương, điều, khoản, điểm, nội dung, kèm nhãn đầy đủ và cha.

    `parent-id` chỉ có ở khoảng một nửa số đoạn, nên cấp bậc dựng bằng ngăn xếp theo thứ tự đoạn.
    Đoạn không có id, hoặc trùng id với đoạn trước (tiêu đề chương hai dòng), được gộp vào đơn vị
    trước.
    """
    out: list[DonVi] = []
    vt: dict[str, str] = {}
    ngan_xep: list[DonVi] = []  # các đơn vị đang mở, từ chương xuống điểm
    so_ngoai = 0  # số đơn vị ngoài prov-* đã tạo, để đặt uuid

    def them_ngoai(html: str, cuoi: bool) -> None:
        nonlocal so_ngoai
        dau = not any(d.cap in BAC or d.cap == "noi_dung" for d in out)
        for phan in [html] if dau else _cat_phu_luc(html):
            text = chuan_hoa_text(phan)
            if not text:
                continue
            if dau:
                cap, nhan, cha = "mo_dau", "Phần mở đầu", None
            elif _PHU_LUC.match(text):
                cap, nhan, cha = "phu_luc", _tieu_de(phan)[:80], None
            elif cuoi:
                cap, nhan, cha = "phu_luc", "Phần cuối", None
            else:
                truoc = ngan_xep[-1] if ngan_xep else None
                cap, nhan = "phu_luc", f"{truoc.nhan if truoc else 'Văn bản'} (bảng)"
                cha = truoc.uuid if truoc else None
            out.append(DonVi(f"{cap}-{so_ngoai}", len(out), cap, nhan, text, cha))
            so_ngoai += 1

    het = 0
    for m in _PROV.finditer(noi_dung):
        them_ngoai(noi_dung[het : m.start()], cuoi=False)
        het = m.end()
        attrs, inner = m.group(2), m.group(3)
        cls = re.search(r'class="(prov-[\w-]+)', attrs).group(1)
        m_id = re.search(r'(?<![\w-])id="([^"]+)"', attrs)
        uid = m_id.group(1) if m_id else None
        text = chuan_hoa_text(inner)
        if not text:
            continue
        if uid is None or (out and uid == out[-1].uuid):
            if out:
                out[-1].text += " " + text
            continue
        cap = CAP.get(cls, cls)
        so_m = _SO.match(text) if cap != "noi_dung" else None
        so = so_m.group(1) if so_m else ""
        if cap == "chuong":
            vt = {"chuong": so}
        elif cap == "dieu":
            vt = {"chuong": vt.get("chuong", ""), "dieu": so}
        elif cap == "khoan":
            vt = {k: v for k, v in vt.items() if k in ("chuong", "dieu")} | {"khoan": f"khoản {so}"}
        elif cap == "diem":
            giu = ("chuong", "dieu", "khoan")
            vt = {k: v for k, v in vt.items() if k in giu} | {"diem": f"điểm {so}"}
        nhan = " ".join(v for k in ("dieu", "khoan", "diem") if (v := vt.get(k)))
        nhan = nhan or vt.get("chuong", "")
        if cap == "noi_dung":
            nhan = (nhan + " (nội dung)").strip()

        bac = BAC.get(cap)
        if bac is not None:
            while ngan_xep and BAC[ngan_xep[-1].cap] >= bac:
                ngan_xep.pop()
        dv = DonVi(uid, len(out), cap, nhan, text, ngan_xep[-1].uuid if ngan_xep else None)
        out.append(dv)
        if bac is not None:
            ngan_xep.append(dv)
    them_ngoai(noi_dung[het:], cuoi=True)
    return out


def meta_loc(doc: dict[str, Any]) -> dict[str, Any]:
    """Metadata giữ lại: các trường TRUONG_META cùng id, reviewStatus. Không có trường định kỳ."""
    return {k: doc.get(k) for k in (*TRUONG_META, "id", "reviewStatus")}


def ghi_parsed(
    thu_muc: Path, vb_id: str, url: str | None, doc: dict[str, Any], don_vi: list[DonVi]
) -> Path:
    """Ghi parsed/{id}.json, đầu vào của build_db (D2)."""
    out = {
        "id": vb_id,
        "nguon": "vbpl_gov",
        "url": url,
        "meta": meta_loc(doc),
        "don_vi": [asdict(d) for d in don_vi],
    }
    thu_muc.mkdir(parents=True, exist_ok=True)
    p = thu_muc / f"{vb_id}.json"
    tam = p.with_suffix(".json.tmp")
    tam.write_text(json.dumps(out, ensure_ascii=False), encoding="utf-8")
    tam.replace(p)
    return p
