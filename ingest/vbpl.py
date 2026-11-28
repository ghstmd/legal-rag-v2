"""Khớp ghi chú pháp điển với bộ tmquan/thuvienphapluat-vn-vbpl và rút quan hệ giữa văn bản.

Chỉ có hàm thuần và hàm đọc parquet, không đụng SQLite. `pipeline/build_db.py` ghi vào legal.db.

Kết quả khảo sát bộ vbpl (revision 705ade58…), dùng để chọn cách làm:
- `doc_number` là slug URL ("05/2010/QD-UBND-CHUC-NANG-…"), `title` là slug không dấu.
  Số hiệu thật lấy từ dòng "Số:" ở đầu `vn_text` (có ở khoảng 96% dòng).
- Một số hiệu có thể ứng với nhiều dòng: bản sao trùng toàn văn, Luật và Nghị quyết cùng số
  của Quốc hội, văn bản hợp nhất. Lọc theo loại văn bản, gộp bản sao trùng toàn văn;
  còn nhiều thì mơ hồ, không đoán.
- `citations` chỉ là nhắc tới (external_mention, external, self, anaphora, parent_law),
  không có loại quan hệ. `parent_acts` chỉ có ở khoảng 1% dòng, ý nghĩa không rõ. Không dùng
  hai trường này để dựng cạnh, chỉ dùng `citations` để lọc nhanh văn bản cần đọc.
- Quan hệ giữa văn bản lấy từ ba nguồn có cấu trúc rõ:
  1. ghi chú nguồn của pháp điển: "… có nội dung được sửa đổi bởi Điều 1 Thông tư số …";
  2. trích yếu mở đầu bằng động từ: "THÔNG TƯ SỬA ĐỔI, BỔ SUNG MỘT SỐ ĐIỀU CỦA THÔNG TƯ SỐ …";
  3. điều khoản hiệu lực: "Thông tư này thay thế Thông tư số …",
     "Thông tư số … hết hiệu lực kể từ ngày …".
"""

from __future__ import annotations

import glob
import hashlib
import re
from collections import Counter, defaultdict
from collections.abc import Iterable
from dataclasses import dataclass, field
from pathlib import Path

import pyarrow as pa
import pyarrow.compute as pc
import pyarrow.parquet as pq

from ingest.phapdien import dieu_node_id

# --------------------------------------------------------------------------- số hiệu

# "128/2025/QĐ-UBND", "18 /2018/TT-NHNN", "73-CP", "23-L/CTN"
NUMBER = r"(\d+[a-z]?(?:\s*/\s*[0-9A-Za-zĐđ][0-9A-Za-zĐđ\-–.]*)+|\d+-[A-Za-zĐđ][0-9A-Za-zĐđ\-–/]*)"
DOC_TYPES = (
    "Hiến pháp",
    "Bộ luật",
    "Luật",
    "Pháp lệnh",
    "Nghị định",
    "Nghị quyết liên tịch",
    "Nghị quyết",
    "Thông tư liên tịch",
    "Thông tư",
    "Quyết định",
    "Chỉ thị",
    "Lệnh",
    "Sắc lệnh",
    "Văn bản hợp nhất",
)
_TYPES = "|".join(DOC_TYPES)
# "<Loại> [số] <số hiệu>", cả chữ hoa ("THÔNG TƯ SỐ 17/2014/TT-BYT")
MENTION_RE = re.compile(rf"(?<!\w)({_TYPES})\s+(?:số\s+)?{NUMBER}", re.IGNORECASE)
SO_LINE_RE = re.compile(rf"[Ss][ốỐ]\s*(?:hiệu)?\s*[:：]\s*{NUMBER}")
# Dòng "Số:" hay bị vỡ khoảng trắng kiểu OCR: "Số: 1 45/2020 /N Đ -CP", "S ố: 58/2017/NĐ-CP",
# "Luật số: 79/2006/QH⏎ 11". Lấy cả đoạn ký tự có thể thuộc số hiệu rồi mới bỏ khoảng trắng.
SO_LABEL_RE = re.compile(r"[Ss]\s?[ốỐ]\s*(?:hiệu)?\s*[:：]\s*")
SO_CHUNK_RE = re.compile(r"[0-9A-Za-zĐđ/\-–.\s]{1,60}")
NUMBER_FULL_RE = re.compile(
    r"\d+[a-z]?(?:/[0-9A-Za-zĐđ][0-9A-Za-zĐđ\-.]*)+|\d+-[A-Za-zĐđ][0-9A-Za-zĐđ\-/]*"
)
# Loại văn bản dùng để lọc ứng viên: Luật và Bộ luật là một nhóm, Thông tư và TTLT một nhóm.
TYPE_FAMILY = {
    "hiến pháp": "hien_phap",
    "bộ luật": "luat",
    "luật": "luat",
    "pháp lệnh": "phap_lenh",
    "nghị định": "nghi_dinh",
    "nghị quyết liên tịch": "nghi_quyet",
    "nghị quyết": "nghi_quyet",
    "thông tư liên tịch": "thong_tu",
    "thông tư": "thong_tu",
    "quyết định": "quyet_dinh",
    "chỉ thị": "chi_thi",
    "lệnh": "lenh",
    "sắc lệnh": "sac_lenh",
    "văn bản hợp nhất": "vbhn",
}
# Loại văn bản có thể sửa đổi, thay thế, bãi bỏ văn bản khác.
NORMATIVE_TYPES = (
    "Hiến pháp",
    "Bộ luật",
    "Luật",
    "Pháp lệnh",
    "Nghị định",
    "Nghị quyết",
    "Nghị quyết liên tịch",
    "Thông tư",
    "Thông tư liên tịch",
    "Quyết định",
    "Lệnh",
)


def number_key(s: str) -> str:
    """Khóa so khớp: bỏ khoảng trắng, chữ hoa, Đ → D, bỏ số 0 ở đầu ("05/2021" = "5/2021")."""
    s = re.sub(r"\s+", "", s).upper().replace("Đ", "D").replace("–", "-")
    return re.sub(r"^0+(?=\d)", "", s.rstrip(".-/"))


def clean_number(s: str) -> str:
    """Số hiệu để hiển thị: bỏ khoảng trắng, giữ chữ như văn bản."""
    return re.sub(r"\s+", "", s).replace("–", "-").rstrip(".-/")


def type_family(loai: str | None) -> str | None:
    return TYPE_FAMILY.get(loai.casefold()) if loai else None


def canonical_type(s: str) -> str:
    """'THÔNG TƯ' → 'Thông tư'."""
    low = s.casefold()
    for t in DOC_TYPES:
        if t.casefold() == low:
            return t
    return s


def _number_from_chunk(chunk: str) -> str | None:
    tokens = chunk.split()
    # Bỏ các từ ở cuối là tên địa danh, "ngày"…: có chữ thường mà không có số, "/" hay "-".
    while tokens and not re.search(r"[\d/\-–]", tokens[-1]) and re.search(r"[a-z]", tokens[-1]):
        tokens.pop()
    s = clean_number("".join(tokens))
    return s if s and NUMBER_FULL_RE.fullmatch(s.replace("–", "-")) else None


def number_from_text(text: str | None) -> str | None:
    """Số hiệu ở dòng "Số:" trong phần đầu văn bản, chịu được khoảng trắng chen giữa."""
    if not text:
        return None
    head = text[:1500]
    lm = SO_LABEL_RE.search(head)
    if lm:
        cm = SO_CHUNK_RE.match(head, lm.end())
        if cm:
            chunk = cm.group(0)
            nxt = head[cm.end() : cm.end() + 1]
            if nxt.isalpha():  # dừng giữa một từ có dấu ("Hà"): bỏ mảnh từ đó
                chunk = re.sub(r"\S*$", "", chunk)
            n = _number_from_chunk(chunk)
            if n:
                return n
    m = SO_LINE_RE.search(head)
    return clean_number(m.group(1)) if m else None


@dataclass(frozen=True)
class DocMention:
    loai: str
    so_hieu: str
    key: str
    dieu: str | None = None  # "Điều 15" → "15", nếu có

    @property
    def family(self) -> str | None:
        return type_family(self.loai)


def _mention(m: re.Match[str], dieu: str | None = None) -> DocMention:
    return DocMention(
        canonical_type(m.group(1)), clean_number(m.group(2)), number_key(m.group(2)), dieu
    )


# --------------------------------------------------------------------------- ghi chú nguồn

DIEU_BEFORE_RE = re.compile(r"Điều\s+(\d+[a-zđ]?)\s*$")
VERBS_RE = re.compile(r"sửa đổi|bổ sung|bãi bỏ|hủy bỏ|thay thế|ngưng hiệu lực|đình chỉ", re.I)
VERB_TYPE = {
    "sửa đổi": "SUA_DOI",
    "bổ sung": "SUA_DOI",
    "bãi bỏ": "BAI_BO",
    "hủy bỏ": "BAI_BO",
    "thay thế": "THAY_THE",
    "hướng dẫn": "HUONG_DAN",
    "quy định chi tiết": "HUONG_DAN",
}


@dataclass(frozen=True)
class Amendment:
    mention: DocMention
    hanh_vi: tuple[str, ...]  # động từ trong ghi chú, ví dụ ("sửa đổi", "bổ sung")
    types: tuple[str, ...]  # loại cạnh suy ra được; rỗng nếu không quy được cho văn bản này


@dataclass(frozen=True)
class SourceNote:
    main: DocMention
    amendments: tuple[Amendment, ...] = ()
    # Quan hệ của chính văn bản gốc nêu trong trích yếu của nó (ví dụ "sửa đổi … của Thông tư X").
    main_relations: tuple[tuple[str, DocMention], ...] = ()
    other_mentions: int = 0  # văn bản được nhắc mà không thuộc hai loại trên


def _verbs(s: str) -> tuple[str, ...]:
    seen: list[str] = []
    for v in VERBS_RE.findall(s):
        v = v.lower()
        if v not in seen:
            seen.append(v)
    return tuple(seen)


def parse_source_note(text: str | None) -> SourceNote | None:
    """Tách văn bản gốc và các văn bản sửa đổi, bãi bỏ … ra khỏi ghi chú nguồn của một điều.

    Dạng: "(Điều X <Loại> số N [trích yếu], có hiệu lực …
    [, <hành vi> bởi Điều Y <Loại> số M …; …])".
    """
    if not text:
        return None
    t = " ".join(text.split())
    ms = list(MENTION_RE.finditer(t))
    if not ms:
        return None
    first = ms[0]
    d = DIEU_BEFORE_RE.search(t[: first.start()])
    main = _mention(first, d.group(1) if d else None)

    by = [m.start() for m in re.finditer(r"\sbởi\s", t)]
    groups: dict[int, list[tuple[re.Match[str], int]]] = defaultdict(list)  # vị trí "bởi" -> mục
    main_rel: list[tuple[str, DocMention]] = []
    other = 0
    for i, m in enumerate(ms[1:], 1):
        if number_key(m.group(2)) == main.key:
            continue
        p = max((b for b in by if first.end() <= b < m.start()), default=None)
        if p is not None:
            groups[p].append((m, i))
            continue
        # Nằm trong trích yếu của văn bản gốc: chỉ nhận khi đứng ngay sau động từ.
        between = t[ms[i - 1].end() : m.start()]
        v = re.match(
            r"^\s*(?:về việc\s+|về\s+)?(sửa đổi, bổ sung|sửa đổi|bổ sung|bãi bỏ|thay thế|"
            r"hướng dẫn|quy định chi tiết)\b[^,;()]{0,80}?\bcủa\s+$",
            between,
            re.I,
        )
        if i == 1 and v:
            main_rel.append((VERB_TYPE[v.group(1).lower().split(",")[0]], _mention(m)))
        else:
            other += 1

    amendments: list[Amendment] = []
    for p, items in sorted(groups.items()):
        prev_end = ms[items[0][1] - 1].end()
        verbs = _verbs(t[prev_end:p])
        types = tuple(dict.fromkeys(VERB_TYPE[v] for v in verbs if v in VERB_TYPE))
        # Nhiều văn bản trong một vế mà hành vi lẫn loại (vừa sửa đổi vừa bãi bỏ):
        # không biết văn bản nào làm gì, nên không quy loại cạnh.
        if len(items) > 1 and len(types) > 1:
            types = ()
        for m, i in items:
            dm = DIEU_BEFORE_RE.search(t[ms[i - 1].end() : m.start()])
            amendments.append(Amendment(_mention(m, dm.group(1) if dm else None), verbs, types))
    return SourceNote(main, tuple(amendments), tuple(main_rel), other)


def parse_external_item(raw: str) -> DocMention | None:
    """Mục "liên quan" trỏ tới điều của văn bản gốc:
    "Điều 12. Nơi cư trú của công dân của Luật 81/2006/QH11 Cư trú ban hành ngày …"."""
    t = " ".join(raw.split())
    d = re.match(r"^Điều\s+(\d+[a-zđ]?)\b", t)
    if not d:
        return None
    for m in MENTION_RE.finditer(t):
        if t[: m.start()].endswith("của "):
            return _mention(m, d.group(1))
    return None


# --------------------------------------------------------------------------- văn bản vbpl


BODY_START_RE = re.compile(r"Căn\s+cứ|Theo\s+đề\s+nghị|Xét\s+đề\s+nghị|Thực\s+hiện\s")
DATE_RE = re.compile(r"ngày\s*(\d{1,2})\s*tháng\s*(\d{1,2})\s*năm\s*(\d{4})", re.I)
HEADING_RE = re.compile(
    r"(?<!\w)(HIẾN PHÁP|BỘ LUẬT|LUẬT|PHÁP LỆNH|NGHỊ ĐỊNH|NGHỊ QUYẾT LIÊN TỊCH|NGHỊ QUYẾT|"
    r"THÔNG TƯ LIÊN TỊCH|THÔNG TƯ|QUYẾT ĐỊNH|CHỈ THỊ|LỆNH|SẮC LỆNH)(?!\w)\s*"
)
# Tên cơ quan ban hành lặp lại ở cuối phần đầu ("… TỈNH HÀ NAM UỶ BAN NHÂN DÂN TỈNH HÀ NAM").
ISSUER_RE = re.compile(
    r"\s(?:ỦY BAN NHÂN DÂN|UỶ BAN NHÂN DÂN|BỘ TRƯỞNG|THỦ TƯỚNG CHÍNH PHỦ|CHỦ TỊCH|"
    r"HỘI ĐỒNG NHÂN DÂN|THỐNG ĐỐC|TỔNG KIỂM TOÁN|CHÁNH ÁN|VIỆN TRƯỞNG|ỦY BAN THƯỜNG VỤ QUỐC HỘI|"
    r"QUỐC HỘI|CHÍNH PHỦ)\b"
)


def _strip_issuer_tail(s: str) -> str:
    """Bỏ tên cơ quan ban hành lặp lại ở cuối trích yếu: phần đuôi viết hoa toàn bộ, bắt đầu
    bằng tên cơ quan không đứng sau "CỦA"."""
    for m in ISSUER_RE.finditer(s):
        tail = s[m.start() :]
        if not s[: m.start()].endswith("CỦA") and tail == tail.upper():
            return s[: m.start()]
    return s


def _header(text: str) -> tuple[str, int] | None:
    """Phần đầu văn bản (đã gộp khoảng trắng) từ sau dòng "Số:" tới trước "Căn cứ"."""
    head = " ".join(text[:5000].split())
    lm = SO_LABEL_RE.search(head[:1500])
    cm = SO_CHUNK_RE.match(head, lm.end()) if lm else None
    start = cm.end() if cm else 0
    cut = BODY_START_RE.search(head, start)
    if not cut:
        return None
    return head[start : cut.start()], start


def extract_title(text: str | None) -> str | None:
    """Trích yếu: phần sau tên loại văn bản ("QUYẾT ĐỊNH", "THÔNG TƯ" …) trong phần đầu."""
    if not text:
        return None
    h = _header(text)
    if not h:
        return None
    region = h[0]
    d = DATE_RE.search(region)
    if d:
        region = region[d.end() :]
    m = HEADING_RE.search(region)
    if not m:
        return None
    ty = _strip_issuer_tail(region[m.end() :]).strip(" .,;-")
    return ty[:500] or None


def extract_date(text: str | None) -> str | None:
    """Ngày ban hành trong phần đầu, dạng ISO."""
    if not text:
        return None
    m = DATE_RE.search(" ".join(text[:1500].split()))
    if not m:
        return None
    d, mo, y = (int(x) for x in m.groups())
    return f"{y:04d}-{mo:02d}-{d:02d}" if 1 <= d <= 31 and 1 <= mo <= 12 else None


def iso_date(s: str | None) -> str | None:
    """'27/12/2017' → '2017-12-27'. Giá trị khác thì None."""
    if not s:
        return None
    m = re.match(r"^\s*(\d{1,2})/(\d{1,2})/(\d{4})", s)
    if not m:
        return None
    d, mo, y = (int(x) for x in m.groups())
    return f"{y:04d}-{mo:02d}-{d:02d}"


STATUS_RE = re.compile(
    r"^(Còn hiệu lực|Hết hiệu lực|Ngưng hiệu lực|Chưa có hiệu lực|Không còn phù hợp|Không xác định)"
)


def clean_status(s: str | None) -> str | None:
    """Giữ các giá trị tình trạng có nghĩa; bỏ rác như "Đã biết …"."""
    return s.strip() if s and STATUS_RE.match(s.strip()) else None


# --------------------------------------------------------------------------- quan hệ trong văn bản


@dataclass(frozen=True)
class DocRelation:
    type: str  # SUA_DOI | BAI_BO | THAY_THE | HUONG_DAN
    target: DocMention
    rule: str  # trich_yeu | hieu_luc_thay_the | hieu_luc_bai_bo | het_hieu_luc
    context: str


HEADER_VERB_RE = re.compile(
    r"^(?:VỀ VIỆC\s+|VỀ\s+)?((?:SỬA ĐỔI|BỔ SUNG|BÃI BỎ|THAY THẾ|HƯỚNG DẪN|QUY ĐỊNH CHI TIẾT)"
    r"(?:\s*(?:,|VÀ)\s*(?:SỬA ĐỔI|BỔ SUNG|BÃI BỎ|THAY THẾ))*)\b",
    re.I,
)
THIS_BEFORE_RE = re.compile(
    r"\b(?:Hiến pháp|Bộ luật|Luật|Pháp lệnh|Nghị định|Nghị quyết|Thông tư|Quyết định|Lệnh)"
    r"(?: liên tịch)? này(?:\s+có hiệu lực[^.;]{0,160}?)?\s*,?\s+(?:và\s+)?$",
    re.I,
)
EFFECT_VERB_RE = re.compile(r"\b(thay thế|bãi bỏ)\s*:?\s*", re.I)
EXPIRE_RE = re.compile(r"\bhết hiệu lực(?:\s+thi hành)?\s+(?:kể\s+)?từ\s+ngày", re.I)
# Văn bản đứng ngay sau ranh giới vế: đầu đoạn, ";", ":", "2.", "a)"; có thể kèm "toàn bộ",
# "các", hoặc "Điều 5 (của)" khi chỉ bãi bỏ, thay thế một phần.
_BOUNDARY_TAIL = r"\s*(?:toàn bộ\s+|các\s+|(?:Điều|khoản|điểm)\s[^.;:]{0,60}?\s(?:của\s+)?)?$"
BOUNDARY_RE = re.compile(r"(?:[.;:]|\d+\.|[a-zđ]\))" + _BOUNDARY_TAIL, re.I)
BOUNDARY_AT_START_RE = re.compile(r"^" + _BOUNDARY_TAIL, re.I)


def _at_boundary(s: str, pos: int, look: int = 80) -> bool:
    """Vị trí pos của s có đứng ngay sau ranh giới vế không. Đầu chuỗi s cũng là ranh giới;
    đầu lát cắt nhìn lại thì không."""
    a = max(0, pos - look)
    pre = s[a:pos]
    return bool(BOUNDARY_RE.search(pre) or (a == 0 and BOUNDARY_AT_START_RE.search(pre)))


def _types_from_verbs(verbs: str) -> tuple[str, ...]:
    out: list[str] = []
    for v in re.split(r"\s*(?:,|VÀ)\s*", verbs, flags=re.I):
        ty = VERB_TYPE.get(v.lower())
        if ty and ty not in out:
            out.append(ty)
    return tuple(out)


def header_relations(text: str) -> list[DocRelation]:
    """Quan hệ nêu ở trích yếu mở đầu bằng động từ ("THÔNG TƯ SỬA ĐỔI … CỦA THÔNG TƯ SỐ X").
    Chỉ lấy văn bản đầu tiên sau động từ: các văn bản sau thường là phần mô tả của nó."""
    h = _header(text)
    if not h:
        return []
    region = h[0]
    d = DATE_RE.search(region)
    if d:
        region = region[d.end() :]
    hm = HEADING_RE.search(region)
    if not hm:
        return []
    rest = region[hm.end() :]
    vm = HEADER_VERB_RE.match(rest)
    if not vm:
        return []
    m = MENTION_RE.search(rest, vm.end())
    if not m:
        return []
    gap = rest[vm.end() : m.start()]
    if len(gap) > 120 or not (
        re.search(r"\bCỦA\s*$", gap, re.I) or re.fullmatch(r"\s*(?:TOÀN BỘ\s+|CÁC\s+)?", gap, re.I)
    ):
        return []
    ctx = rest[: m.end() + 60].strip()
    return [DocRelation(ty, _mention(m), "trich_yeu", ctx) for ty in _types_from_verbs(vm.group(1))]


def _body(text: str) -> str:
    h = _header(text)
    flat = " ".join(text.split())
    return flat[h[1] + len(h[0]) :] if h else flat


def _ctx(s: str, a: int, b: int) -> str:
    """Đoạn s[a:b] nới ra tới ranh giới từ ở hai đầu."""
    a, b = max(0, a), min(len(s), b)
    while a > 0 and not s[a - 1].isspace():
        a -= 1
    while b < len(s) and not s[b].isspace():
        b += 1
    return s[a:b].strip()


def effect_relations(text: str) -> list[DocRelation]:
    """Quan hệ nêu trong điều khoản hiệu lực:
    - "<Loại> này [có hiệu lực …] thay thế/bãi bỏ [: a)] <loại> số X; b) …"
    - "<loại> số X … hết hiệu lực kể từ ngày …" (X đứng đầu vế, không có văn bản khác xen giữa)."""
    body = _body(text)
    out: list[DocRelation] = []
    for vm in EFFECT_VERB_RE.finditer(body):
        tm = THIS_BEFORE_RE.search(body[max(0, vm.start() - 220) : vm.start()])
        if not tm or re.search(r"đến khi|cho đến|quy định khác|văn bản khác", tm.group(0), re.I):
            continue
        ty = "THAY_THE" if vm.group(1).lower() == "thay thế" else "BAI_BO"
        rule = "hieu_luc_thay_the" if ty == "THAY_THE" else "hieu_luc_bai_bo"
        seg_end = body.find(". ", vm.end())
        seg = body[vm.end() : seg_end if seg_end > 0 else len(body)][:1500]
        for m in MENTION_RE.finditer(seg):
            if _at_boundary(seg, m.start()):
                ctx = _ctx(body, vm.start() - 60, vm.end() + m.end() + 40)
                out.append(DocRelation(ty, _mention(m), rule, ctx))
    for em in EXPIRE_RE.finditer(body):
        w0 = max(0, em.start() - 260)
        window = body[w0 : em.start()]
        ms = list(MENTION_RE.finditer(window))
        if not ms:
            continue
        m = ms[-1]  # văn bản gần nhất trước "hết hiệu lực"
        if re.search(r"[.;]", window[m.end() :]):
            continue
        if not _at_boundary(body, w0 + m.start()):
            continue
        ctx = _ctx(body, w0 + m.start() - 20, em.end() + 30)
        out.append(DocRelation("BAI_BO", _mention(m), "het_hieu_luc", ctx))
    return out


def doc_relations(text: str) -> list[DocRelation]:
    return header_relations(text) + effect_relations(text)


# --------------------------------------------------------------------------- đọc parquet


@dataclass
class VbMeta:
    id: str
    shard: int
    row: int
    loai: str | None
    so_hieu: str | None
    key: str | None
    issuer: str | None
    url: str | None
    issue_date: str | None
    effective_date: str | None
    status: str | None
    text_len: int

    @property
    def family(self) -> str | None:
        return type_family(self.loai)


META_COLUMNS = ["id", "doc_type", "issuer", "url", "issue_date", "effective_date", "status"]


def shard_files(vb_dir: Path) -> list[Path]:
    files = sorted(Path(p) for p in glob.glob(str(vb_dir / "*.parquet")))
    if not files:
        raise FileNotFoundError(f"không có file parquet trong {vb_dir}; chạy `make ingest` trước")
    return files


def scan_index(files: list[Path]) -> list[VbMeta]:
    """Lượt 1: metadata và số hiệu (dòng "Số:") của mọi văn bản. Chỉ đọc phần đầu toàn văn."""
    out: list[VbMeta] = []
    for si, f in enumerate(files):
        t = pq.read_table(f, columns=[*META_COLUMNS, "vn_text"])
        text = pc.fill_null(t["vn_text"], "")
        heads = pc.utf8_slice_codeunits(text, 0, 1500).to_pylist()
        lens = pc.utf8_length(text).to_pylist()
        cols = {c: t[c].to_pylist() for c in META_COLUMNS}
        for i, head in enumerate(heads):
            so = number_from_text(head)
            out.append(
                VbMeta(
                    id=str(cols["id"][i]),
                    shard=si,
                    row=i,
                    loai=cols["doc_type"][i],
                    so_hieu=so,
                    key=number_key(so) if so else None,
                    issuer=cols["issuer"][i],
                    url=cols["url"][i],
                    issue_date=cols["issue_date"][i],
                    effective_date=cols["effective_date"][i],
                    status=cols["status"][i],
                    text_len=lens[i],
                )
            )
    return out


# Điểm neo của điều khoản hiệu lực, cú pháp RE2 cho pyarrow.
BODY_ANCHOR_RE2 = r"(?i)hết\s+hiệu\s+lực|này[^.;]{0,220}?(?:thay\s+thế|bãi\s+bỏ)"


@dataclass
class ScanResult:
    texts: dict[str, str]  # id -> toàn văn, chỉ các văn bản cần
    relations: dict[str, list[DocRelation]]  # id văn bản nguồn -> quan hệ tới các khóa cần
    citing_docs: int = 0


def scan_texts(
    files: list[Path],
    metas: list[VbMeta],
    want_ids: set[str],
    target_keys: set[str],
) -> ScanResult:
    """Lượt 2: đọc toàn văn của `want_ids`, và tìm quan hệ trong các văn bản có trích dẫn tới
    một khóa trong `target_keys` (lọc nhanh bằng cột citations, chỉ loại văn bản quy phạm)."""
    by_shard: dict[int, list[int]] = defaultdict(list)
    for m in metas:
        if m.id in want_ids:
            by_shard[m.shard].append(m.row)
    res = ScanResult(texts={}, relations={})
    normative = pa.array(list(NORMATIVE_TYPES))
    number_re = re.compile(NUMBER)
    for si, f in enumerate(files):
        t = pq.read_table(f, columns=["id", "doc_type", "citations"])
        cit = t["citations"].combine_chunks()
        flat = pc.list_flatten(cit)
        parents = pc.list_parent_indices(cit)
        targets = flat.field("target")
        hit_values = []
        for u in pc.unique(targets).to_pylist():
            if u and (m := number_re.search(u)) and number_key(m.group(1)) in target_keys:
                hit_values.append(u)
        citing: set[int] = set()
        if hit_values:
            mask = pc.fill_null(pc.is_in(targets, value_set=pa.array(hit_values)), False)
            rows = set(pc.filter(parents, mask).to_pylist())
            is_norm = pc.fill_null(pc.is_in(t["doc_type"], value_set=normative), False).to_pylist()
            citing = {r for r in rows if is_norm[r]}
        rows = sorted(citing | set(by_shard.get(si, ())))
        if not rows:
            continue
        sub = pq.read_table(f, columns=["id", "vn_text"]).take(rows)
        ids = [str(x) for x in sub["id"].to_pylist()]
        col = pc.fill_null(sub["vn_text"], "")
        # Lọc bằng RE2 (C++) trước: chỉ văn bản có điểm neo mới phải đọc cả toàn văn trong Python.
        has_anchor = pc.match_substring_regex(col, BODY_ANCHOR_RE2).to_pylist()
        heads = pc.utf8_slice_codeunits(col, 0, 5000).to_pylist()
        need_full = [has_anchor[i] or ids[i] in want_ids for i in range(len(rows))]
        full = pc.filter(col, pa.array(need_full)).to_pylist()
        full_iter = iter(full)
        for i, r in enumerate(rows):
            did = ids[i]
            text = next(full_iter) if need_full[i] else heads[i]
            if r in citing:
                res.citing_docs += 1
                rels = header_relations(text)
                if has_anchor[i]:
                    rels += effect_relations(text)
                rels = [x for x in rels if x.target.key in target_keys]
                if rels:
                    res.relations[did] = rels
                    res.texts[did] = text if need_full[i] else heads[i]
            if did in want_ids:
                res.texts[did] = text
    return res


# --------------------------------------------------------------------------- phân giải số hiệu


@dataclass(frozen=True)
class DocResolution:
    status: str  # duy_nhat | theo_loai | ban_sao | khong_tim_thay | mo_ho
    doc_id: str | None = None
    candidates: tuple[str, ...] = ()


def text_hash(text: str) -> str:
    return hashlib.blake2b(" ".join(text.split()).encode(), digest_size=16).hexdigest()


@dataclass
class VbIndex:
    by_key: dict[str, list[VbMeta]] = field(default_factory=lambda: defaultdict(list))
    by_id: dict[str, VbMeta] = field(default_factory=dict)

    @classmethod
    def build(cls, metas: Iterable[VbMeta]) -> VbIndex:
        idx = cls()
        for m in metas:
            idx.by_id[m.id] = m
            if m.key:
                idx.by_key[m.key].append(m)
        return idx

    def candidates(self, mention: DocMention) -> list[VbMeta]:
        """Ứng viên trước khi gộp bản sao: bỏ văn bản hợp nhất (trừ khi tìm đúng VBHN),
        rồi lọc theo nhóm loại văn bản nếu lọc được."""
        cands = list(self.by_key.get(mention.key, ()))
        if mention.family != "vbhn":
            cands = [c for c in cands if c.family != "vbhn"] or cands
        if len(cands) > 1:
            typed = [c for c in cands if c.family == mention.family]
            if typed:
                cands = typed
        return cands

    def resolve(self, mention: DocMention, hashes: dict[str, str]) -> DocResolution:
        cands = self.candidates(mention)
        if not cands:
            return DocResolution("khong_tim_thay")
        if len(cands) == 1:
            n = len(self.by_key[mention.key])
            return DocResolution("duy_nhat" if n == 1 else "theo_loai", cands[0].id)
        groups: dict[str, list[VbMeta]] = defaultdict(list)
        for c in cands:
            groups[hashes.get(c.id, f"?{c.id}")].append(c)
        if len(groups) > 1:
            return DocResolution("mo_ho", candidates=tuple(sorted(c.id for c in cands)))
        # Các bản sao trùng toàn văn: chọn bản có ngày ban hành, rồi bản có id nhỏ nhất.
        best = min(cands, key=lambda c: (c.issue_date is None, int(c.id) if c.id.isdigit() else 0))
        return DocResolution("ban_sao", best.id, tuple(sorted(c.id for c in cands)))


# --------------------------------------------------------------------------- ghép nối


@dataclass(frozen=True)
class Document:
    id: str  # 'vb:<id trên thuvienphapluat>'
    so_hieu: str | None
    so_hieu_khoa: str | None
    loai: str | None
    co_quan: str | None
    title: str
    ngay_ban_hanh: str | None
    ngay_hieu_luc: str | None
    tinh_trang: str | None
    noi_dung_md: str | None
    url: str | None


@dataclass(frozen=True)
class LinkEdge:
    src: str
    dst: str
    type: str
    note: dict[str, object]


@dataclass
class VbplLinks:
    documents: list[Document]
    edges: list[LinkEdge]
    report: dict[str, object]
    unresolved: list[dict[str, object]]


def vb_id(doc_id: str) -> str:
    return f"vb:{doc_id}"


RESOLVED_DOC = ("duy_nhat", "theo_loai", "ban_sao")
MIN_TEXT = 200  # toàn văn ngắn hơn coi như thiếu


def link_documents(
    pd_documents: list[dict[str, object]],
    external_items: list[tuple[str, str]],
    files: list[Path],
    log=print,
    samples_per_rule: int = 20,
) -> VbplLinks:
    """Nối điều pháp điển với văn bản vbpl và dựng quan hệ giữa các văn bản.

    pd_documents: các dòng documents của pháp điển (record_id, source_note_text).
    external_items: (record_id, mục "liên quan" trỏ tới điều của văn bản gốc).
    """
    notes: dict[str, SourceNote] = {}
    stats: dict[str, Counter[str]] = defaultdict(Counter)
    for d in pd_documents:
        text = d.get("source_note_text")
        if not text or not str(text).strip():
            stats["ghi_chu_nguon"]["rong"] += 1
            continue
        stats["ghi_chu_nguon"]["tong"] += 1
        n = parse_source_note(str(text))
        if n is None:
            stats["ghi_chu_nguon"]["khong_co_so_hieu"] += 1
            continue
        notes[str(d["record_id"])] = n
    ext: list[tuple[str, DocMention | None, str]] = [
        (rid, parse_external_item(raw), raw) for rid, raw in external_items
    ]

    mentions: list[DocMention] = []
    for n in notes.values():
        mentions.append(n.main)
        mentions += [a.mention for a in n.amendments]
        mentions += [m for _, m in n.main_relations]
    mentions += [m for _, m, _ in ext if m]
    keys = {m.key for m in mentions}

    log(f"vbpl: lượt 1, đọc số hiệu của {len(files)} shard")
    metas = scan_index(files)
    idx = VbIndex.build(metas)
    want = {c.id for k in keys for c in idx.by_key.get(k, ())}
    log(f"vbpl: lượt 2, đọc toàn văn {len(want)} văn bản và tìm quan hệ")
    scan = scan_texts(files, metas, want, keys)
    hashes = {i: text_hash(t) for i, t in scan.texts.items()}

    memo: dict[tuple[str, str | None], DocResolution] = {}

    def res(m: DocMention) -> DocResolution:
        k = (m.key, m.family)
        if k not in memo:
            memo[k] = idx.resolve(m, hashes)
        return memo[k]

    roles: dict[str, set[str]] = defaultdict(set)  # doc id -> vai trò
    edges: dict[tuple[str, str, str], LinkEdge] = {}
    unresolved: dict[tuple[str, str, str], dict[str, object]] = {}

    def add_edge(src: str, dst: str, ty: str, note: dict[str, object], group: str) -> None:
        if (src, dst, ty) in edges:
            stats[group]["canh_trung"] += 1
            return
        edges[(src, dst, ty)] = LinkEdge(src, dst, ty, note)
        stats["canh"][ty] += 1

    def miss(m: DocMention, r: DocResolution, vai_tro: str) -> None:
        k = (m.key, r.status, vai_tro)
        if k not in unresolved:
            unresolved[k] = {
                "so_hieu": m.so_hieu,
                "loai": m.loai,
                "vai_tro": vai_tro,
                "ly_do": r.status,
                "so_lan": 0,
                **({"ung_vien": [vb_id(c) for c in r.candidates]} if r.candidates else {}),
            }
        unresolved[k]["so_lan"] = int(unresolved[k]["so_lan"]) + 1

    # Ghi chú nguồn: NGUON tới văn bản gốc và văn bản tác động; quan hệ giữa chúng.
    for rid, n in notes.items():
        dieu = dieu_node_id(rid)
        r = res(n.main)
        stats["ghi_chu_nguon"][f"goc_{r.status}"] += 1
        main_id = vb_id(r.doc_id) if r.doc_id else None
        if main_id:
            roles[main_id].add("goc")
            add_edge(dieu, main_id, "NGUON", {"vai_tro": "goc", "dieu": n.main.dieu}, "nguon")
        else:
            miss(n.main, r, "goc")
        for a in n.amendments:
            ra = res(a.mention)
            stats["van_ban_tac_dong"][ra.status] += 1
            if not ra.doc_id:
                miss(a.mention, ra, "tac_dong")
                continue
            aid = vb_id(ra.doc_id)
            roles[aid].add("tac_dong")
            note = {"vai_tro": "tac_dong", "dieu": a.mention.dieu, "hanh_vi": list(a.hanh_vi)}
            add_edge(dieu, aid, "NGUON", note, "nguon")
            if not a.types:
                stats["van_ban_tac_dong"]["khong_ro_hanh_vi"] += 1
            if main_id and aid != main_id:
                for ty in a.types:
                    add_edge(aid, main_id, ty, {"nguon": "ghi_chu_nguon"}, "quan_he")
        for ty, target in n.main_relations:
            rt = res(target)
            if main_id and rt.doc_id and vb_id(rt.doc_id) != main_id:
                roles[vb_id(rt.doc_id)].add("duoc_nhac_trong_trich_yeu")
                add_edge(main_id, vb_id(rt.doc_id), ty, {"nguon": "trich_yeu_ghi_chu"}, "quan_he")

    # Mục "liên quan" trỏ tới điều của văn bản gốc.
    for rid, m, _raw in ext:
        if m is None:
            stats["lien_quan_van_ban"]["khong_co_so_hieu"] += 1
            continue
        r = res(m)
        stats["lien_quan_van_ban"][r.status] += 1
        if r.doc_id:
            did = vb_id(r.doc_id)
            roles[did].add("lien_quan")
            add_edge(
                dieu_node_id(rid),
                did,
                "LIEN_QUAN",
                {"cach": "so_hieu", "dieu": m.dieu},
                "lien_quan",
            )
        else:
            miss(m, r, "lien_quan")

    # Quan hệ tìm trong toàn văn vbpl. Chỉ mở rộng tập văn bản bằng văn bản sửa đổi, thay thế,
    # bãi bỏ văn bản nguồn (gốc hoặc tác động) của pháp điển; HUONG_DAN chỉ nối khi cả hai đầu
    # đã có. Bản sao trùng toàn văn của cùng một văn bản nguồn chỉ tính một lần.
    sources = {d for d, rs in roles.items() if rs & {"goc", "tac_dong"}}
    canon: dict[str, str] = {}
    for did in sorted(scan.relations, key=lambda i: (idx.by_id[i].issue_date is None, i)):
        canon.setdefault(hashes.get(did) or text_hash(scan.texts[did]), did)
    samples: dict[str, list[dict[str, object]]] = defaultdict(list)
    for did, rels in sorted(scan.relations.items()):
        h = hashes.get(did) or text_hash(scan.texts[did])
        if canon[h] != did:
            stats["quan_he_vbpl"]["ban_sao_bo_qua"] += 1
            continue
        src = vb_id(did)
        for rel in rels:
            rt = res(rel.target)
            if not rt.doc_id:
                stats["quan_he_vbpl"][f"dich_{rt.status}"] += 1
                continue
            dst = vb_id(rt.doc_id)
            if dst == src:
                continue
            if dst not in sources or (rel.type == "HUONG_DAN" and src not in roles):
                stats["quan_he_vbpl"]["dich_ngoai_tap"] += 1
                continue
            stats["quan_he_vbpl"][rel.rule] += 1
            roles[src].add("tac_dong_tu_vbpl")
            note = {"nguon": rel.rule, "ngu_canh": rel.context[:300]}
            add_edge(src, dst, rel.type, note, "quan_he")
            if len(samples[rel.rule]) < samples_per_rule:
                samples[rel.rule].append({"src": src, "dst": dst, "type": rel.type, **note})

    documents: list[Document] = []
    for did in sorted(roles):
        raw_id = did.removeprefix("vb:")
        m = idx.by_id[raw_id]
        text = scan.texts.get(raw_id)
        documents.append(
            Document(
                id=did,
                so_hieu=m.so_hieu,
                so_hieu_khoa=m.key,
                loai=m.loai,
                co_quan=m.issuer,
                title=extract_title(text) or " ".join(x for x in (m.loai, m.so_hieu) if x) or did,
                ngay_ban_hanh=iso_date(m.issue_date) or extract_date(text),
                ngay_hieu_luc=iso_date(m.effective_date),
                tinh_trang=clean_status(m.status),
                noi_dung_md=text,
                url=m.url,
            )
        )

    n_notes = stats["ghi_chu_nguon"]["tong"]
    linked = sum(stats["ghi_chu_nguon"][f"goc_{s}"] for s in RESOLVED_DOC)
    role_counts: Counter[str] = Counter(r for rs in roles.values() for r in rs)
    report: dict[str, object] = {
        "chi_muc": {
            "so_van_ban_vbpl": len(metas),
            "co_so_hieu": sum(1 for m in metas if m.key),
            "so_hieu_trung": sum(1 for v in idx.by_key.values() if len(v) > 1),
        },
        "ghi_chu_nguon": {
            **dict(sorted(stats["ghi_chu_nguon"].items())),
            "noi_duoc": linked,
            "ty_le_noi_duoc": round(linked / n_notes, 4) if n_notes else 0.0,
        },
        "van_ban_tac_dong": dict(sorted(stats["van_ban_tac_dong"].items())),
        "lien_quan_van_ban": dict(sorted(stats["lien_quan_van_ban"].items())),
        "quan_he_vbpl": {
            "van_ban_co_trich_dan_toi_van_ban_nguon": scan.citing_docs,
            **dict(sorted(stats["quan_he_vbpl"].items())),
        },
        "van_ban": {
            "tong": len(documents),
            "theo_vai_tro": dict(sorted(role_counts.items())),
            "thieu_toan_van": sum(1 for d in documents if len(d.noi_dung_md or "") < MIN_TEXT),
            "co_tinh_trang": sum(1 for d in documents if d.tinh_trang),
            "khong_tach_duoc_trich_yeu": sum(
                1 for d in documents if d.title == " ".join(x for x in (d.loai, d.so_hieu) if x)
            ),
        },
        "so_canh": dict(sorted(stats["canh"].items())),
        "canh_trung": {g: stats[g]["canh_trung"] for g in ("nguon", "quan_he", "lien_quan")},
        "mau_quan_he_vbpl": dict(samples),
        "ghi_chu_giai_thich": (
            "goc_*: cách phân giải văn bản gốc của ghi chú nguồn (duy_nhat; theo_loai: lọc theo "
            "loại văn bản; ban_sao: các dòng trùng toàn văn, lấy một; khong_tim_thay; mo_ho). "
            "khong_ro_hanh_vi: một vế 'bởi' có nhiều văn bản mà hành vi lẫn loại, chỉ nối NGUON. "
            "quan_he_vbpl: quan hệ tìm trong toàn văn vbpl (trich_yeu, hieu_luc_thay_the, "
            "hieu_luc_bai_bo, het_hieu_luc); dich_ngoai_tap: văn bản đích không phải văn bản nguồn "
            "của pháp điển nên bỏ. parent_acts và citations không dùng làm cạnh: không có loại "
            "quan hệ."
        ),
    }
    return VbplLinks(
        documents=documents,
        edges=list(edges.values()),
        report=report,
        unresolved=sorted(unresolved.values(), key=lambda u: -int(u["so_lan"])),
    )
