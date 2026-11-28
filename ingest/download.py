"""Tải parquet từ Hugging Face theo revision ghim trong config.toml.

Chỉ đọc các cột khai trong config (pyarrow đọc chọn cột, nên cột thừa không đi qua mạng),
luôn bỏ cột embedding, lọc dòng theo `where` nếu có, ép mọi shard về cùng một schema,
ghi ra data/hf/<revision>/<table>/<file>.parquet kèm _manifest.json. Nguồn JSONL được
chuyển sang parquet.

    python -m ingest.download              # tải mọi bộ
    python -m ingest.download --only hdpl  # tải một bộ
    python -m ingest.download --inspect    # in schema + 3 dòng mẫu từ file đã tải
    python -m ingest.download --resolve    # in SHA mới nhất trên HF, không tải
"""

from __future__ import annotations

import argparse
import fnmatch
import json
import os
import re
import sys
import tomllib
from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Protocol

import pyarrow as pa
import pyarrow.compute as pc
import pyarrow.json as pj
import pyarrow.parquet as pq

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_CONFIG = ROOT / "config.toml"

SHA_RE = re.compile(r"^[0-9a-f]{40}$")
DROP_COLUMN_RE = re.compile(r"embedding", re.IGNORECASE)
HF_REMOTE_TEMPLATE = "datasets/{repo_id}@{revision}"
MANIFEST = "_manifest.json"


class FileSystem(Protocol):
    """Phần nhỏ của fsspec mà module cần. HfFileSystem và LocalFileSystem đều thỏa."""

    def ls(self, path: str, detail: bool = ...) -> list[Any]: ...
    def open(self, path: str, mode: str = ...) -> Any: ...


@dataclass(frozen=True)
class Where:
    """Điều kiện lọc dòng. Giá trị null: `==`/`in` loại dòng, `!=`/`not_in` giữ dòng."""

    column: str
    op: str  # == | != | in | not_in
    value: Any


OPS = {"==", "!=", "in", "not_in"}
JSON_SUFFIXES = (".jsonl", ".json")


@dataclass(frozen=True)
class Table:
    name: str
    files: str  # glob, có thể kèm thư mục con, ví dụ "data/qa.jsonl"
    columns: tuple[str, ...] = ()
    where: tuple[Where, ...] = ()


@dataclass(frozen=True)
class Dataset:
    key: str
    repo_id: str
    revision: str
    role: str
    tables: tuple[Table, ...] = field(default_factory=tuple)


class DownloadError(Exception):
    pass


# --------------------------------------------------------------------------- config


def load_datasets(config_path: Path = DEFAULT_CONFIG) -> list[Dataset]:
    with config_path.open("rb") as f:
        cfg = tomllib.load(f)
    out = []
    for key, d in cfg.get("datasets", {}).items():
        tables = tuple(
            Table(
                name=t["name"],
                files=t["files"],
                columns=tuple(t.get("columns", [])),
                where=tuple(Where(w["column"], w["op"], w["value"]) for w in t.get("where", [])),
            )
            for t in d.get("tables", [])
        )
        out.append(
            Dataset(
                key=key,
                repo_id=d["repo_id"],
                revision=d.get("revision", ""),
                role=d.get("role", ""),
                tables=tables,
            )
        )
    return out


def hf_dir_from_config(config_path: Path = DEFAULT_CONFIG) -> Path:
    with config_path.open("rb") as f:
        cfg = tomllib.load(f)
    p = Path(cfg.get("paths", {}).get("hf_dir", "data/hf"))
    return p if p.is_absolute() else ROOT / p


def check_revision(ds: Dataset) -> None:
    if not SHA_RE.match(ds.revision):
        raise DownloadError(
            f"{ds.key}: revision phải là SHA commit đầy đủ 40 ký tự, đang là {ds.revision!r}. "
            "Chạy `make ingest-resolve` để xem SHA rồi ghim vào config.toml."
        )


# --------------------------------------------------------------------------- chọn cột


def select_columns(schema: pa.Schema, wanted: Iterable[str]) -> list[str]:
    """Trả về các cột sẽ đọc. Báo lỗi nếu cột khai trong config không có trong schema."""
    names = schema.names
    wanted = list(wanted)
    if wanted:
        missing = [c for c in wanted if c not in names]
        if missing:
            raise DownloadError(f"cột không có trong schema: {missing}; schema có: {names}")
        cols = wanted
    else:
        cols = names
    return [c for c in cols if not DROP_COLUMN_RE.search(c)]


def where_mask(table: pa.Table, where: Iterable[Where]) -> pa.ChunkedArray | None:
    """Mặt nạ boolean cho các điều kiện (AND). None nếu không có điều kiện."""
    mask = None
    for w in where:
        if w.op not in OPS:
            raise DownloadError(f"op không hỗ trợ: {w.op!r}, chỉ có {sorted(OPS)}")
        if w.column not in table.column_names:
            raise DownloadError(f"cột lọc không có trong schema: {w.column!r}")
        col = table[w.column]
        if w.op in ("==", "!="):
            m = pc.equal(col, pa.scalar(w.value).cast(col.type))
        else:
            m = pc.is_in(col, value_set=pa.array(list(w.value)).cast(col.type))
        negate = w.op in ("!=", "not_in")
        m = pc.fill_null(pc.invert(m) if negate else m, negate)
        mask = m if mask is None else pc.and_(mask, m)
    return mask


def unify(schemas: list[pa.Schema]) -> pa.Schema:
    """Schema chung cho các shard; cột kiểu null ở shard này lấy kiểu của shard khác."""
    return pa.unify_schemas([s.remove_metadata() for s in schemas], promote_options="permissive")


# --------------------------------------------------------------------------- tải


def remote_files(fs: FileSystem, base: str, pattern: str) -> list[str]:
    """File khớp glob, đường dẫn tương đối so với gốc repo. Chỉ glob ở phần tên file."""
    subdir, _, name_pat = pattern.rpartition("/")
    entries = fs.ls(f"{base}/{subdir}" if subdir else base, detail=False)
    names = sorted(e.rsplit("/", 1)[-1] for e in entries)
    return [f"{subdir}/{n}" if subdir else n for n in names if fnmatch.fnmatch(n, name_pat)]


def _local_name(remote: str) -> str:
    name = remote.rsplit("/", 1)[-1]
    for suf in JSON_SUFFIXES:
        if name.endswith(suf):
            return name[: -len(suf)] + ".parquet"
    return name


def _read_remote(
    fs: FileSystem, path: str, t: Table, target: pa.Schema | None
) -> tuple[pa.Table, list[str]]:
    """Đọc một file nguồn: chọn cột, lọc dòng, ép về schema chung. Trả về (bảng, cột giữ)."""
    with fs.open(path, "rb") as fh:
        if path.endswith(JSON_SUFFIXES):
            raw = pj.read_json(fh, read_options=pj.ReadOptions(block_size=1 << 26))
            cols = select_columns(raw.schema, t.columns)
            table = raw.select(sorted(set(cols) | {w.column for w in t.where}))
        else:
            pf = pq.ParquetFile(fh)
            cols = select_columns(pf.schema_arrow, t.columns)
            table = pf.read(columns=sorted(set(cols) | {w.column for w in t.where}))
    mask = where_mask(table, t.where)
    if mask is not None:
        table = table.filter(mask)
    table = table.select(cols).replace_schema_metadata(None)
    if target is not None:
        table = table.cast(pa.schema([target.field(c) for c in cols]))
    return table, cols


def _remote_schema(fs: FileSystem, base: str, files: list[str]) -> pa.Schema | None:
    """Schema chung của các shard parquet, chỉ đọc footer. None với nguồn JSONL."""
    if any(f.endswith(JSON_SUFFIXES) for f in files):
        return None
    schemas = []
    for f in files:
        with fs.open(f"{base}/{f}", "rb") as fh:
            schemas.append(pq.ParquetFile(fh).schema_arrow)
    return unify(schemas)


def _write_atomic(table: pa.Table, dest: Path) -> None:
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_suffix(dest.suffix + ".part")
    pq.write_table(table, tmp, compression="zstd")
    os.replace(tmp, dest)


def download_dataset(
    ds: Dataset,
    fs: FileSystem,
    out_root: Path,
    remote_template: str = HF_REMOTE_TEMPLATE,
    force: bool = False,
    log=print,
) -> Path:
    """Tải các bảng của một bộ vào out_root/<revision>/. Trả về thư mục đích."""
    check_revision(ds)
    base = remote_template.format(repo_id=ds.repo_id, revision=ds.revision)
    dest_root = out_root / ds.revision
    manifest: dict[str, Any] = {
        "dataset": ds.key,
        "repo_id": ds.repo_id,
        "revision": ds.revision,
        "role": ds.role,
        "downloaded_at": datetime.now(UTC).isoformat(timespec="seconds"),
        "tables": {},
    }
    for t in ds.tables:
        files = remote_files(fs, base, t.files)
        if not files:
            raise DownloadError(f"{ds.key}.{t.name}: không có file khớp {t.files!r} trong {base}")
        entry: dict[str, Any] = {
            "files": [],
            "columns": None,
            "where": [w.__dict__ for w in t.where],
            "rows": 0,
        }
        todo = [f for f in files if force or not (dest_root / t.name / _local_name(f)).exists()]
        target = _remote_schema(fs, base, files) if len(files) > 1 and todo else None
        for name in files:
            dest = dest_root / t.name / _local_name(name)
            if name not in todo:
                pf = pq.ParquetFile(dest)
                rows, cols = pf.metadata.num_rows, pf.schema_arrow.names
                log(f"  = {ds.key}.{t.name}/{dest.name}: đã có ({rows} dòng)")
            else:
                table, cols = _read_remote(fs, f"{base}/{name}", t, target)
                _write_atomic(table, dest)
                rows = table.num_rows
                log(f"  + {ds.key}.{t.name}/{dest.name}: {rows} dòng, {len(cols)} cột")
            entry["files"].append(dest.name)
            entry["columns"] = cols
            entry["rows"] += rows
        manifest["tables"][t.name] = entry
    dest_root.mkdir(parents=True, exist_ok=True)
    (dest_root / MANIFEST).write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    return dest_root


# --------------------------------------------------------------------------- xem


def _short(v: Any, limit: int) -> Any:
    if isinstance(v, str):
        v = v.replace("\n", "\\n")
        return v if len(v) <= limit else f"{v[:limit]}… (+{len(v) - limit} ký tự)"
    if isinstance(v, list):
        head = [_short(x, limit) for x in v[:3]]
        return [*head, f"… (+{len(v) - 3} phần tử)"] if len(v) > 3 else head
    if isinstance(v, dict):
        return {k: _short(x, limit) for k, x in v.items()}
    return v


def inspect_dataset(ds: Dataset, out_root: Path, n: int = 3, limit: int = 240) -> str:
    """Schema, số dòng và n dòng mẫu của mỗi bảng đã tải."""
    dest_root = out_root / ds.revision
    lines = [f"# {ds.key}  {ds.repo_id}@{ds.revision}  (role={ds.role})"]
    for t in ds.tables:
        files = sorted((dest_root / t.name).glob("*.parquet"))
        if not files:
            lines.append(f"## {t.name}: chưa tải")
            continue
        pfs = [pq.ParquetFile(f) for f in files]
        rows = sum(p.metadata.num_rows for p in pfs)
        lines.append(f"## {t.name}: {rows} dòng, {len(files)} file")
        lines.append(unify([p.schema_arrow for p in pfs]).to_string(show_schema_metadata=False))
        sample: list[dict[str, Any]] = []
        for f in files:
            for batch in pq.ParquetFile(f).iter_batches(batch_size=n):
                sample.extend(batch.to_pylist()[: n - len(sample)])
                if len(sample) >= n:
                    break
            if len(sample) >= n:
                break
        for i, row in enumerate(sample, 1):
            lines.append(f"--- dòng mẫu {i}")
            lines.append(json.dumps(_short(row, limit), ensure_ascii=False, indent=2, default=str))
    return "\n".join(lines)


# --------------------------------------------------------------------------- CLI


def _load_dotenv(path: Path = ROOT / ".env") -> None:
    if not path.exists():
        return
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            k, v = line.split("=", 1)
            if v.strip():
                os.environ.setdefault(k.strip(), v.strip())


def _hf_fs():
    from huggingface_hub import HfFileSystem

    return HfFileSystem(token=os.environ.get("HF_TOKEN") or None)


def _resolve(datasets: list[Dataset]) -> int:
    from huggingface_hub import HfApi

    api = HfApi(token=os.environ.get("HF_TOKEN") or None)
    status = 0
    for ds in datasets:
        try:
            sha = api.dataset_info(ds.repo_id).sha
        except Exception as e:
            print(f"{ds.key:10} {ds.repo_id}: KHÔNG truy cập được ({type(e).__name__})")
            status = 1
            continue
        mark = "khớp" if sha == ds.revision else f"khác (đang ghim {ds.revision or 'trống'})"
        print(f"{ds.key:10} {ds.repo_id}: main = {sha}  {mark}")
    return status


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawTextHelpFormatter)
    ap.add_argument("--config", type=Path, default=DEFAULT_CONFIG)
    ap.add_argument("--only", nargs="*", help="chỉ xử lý các bộ này (khóa trong config)")
    ap.add_argument("--force", action="store_true", help="tải lại cả file đã có")
    ap.add_argument("--inspect", action="store_true", help="in schema và dòng mẫu, không tải")
    ap.add_argument("--resolve", action="store_true", help="in SHA mới nhất trên HF, không tải")
    args = ap.parse_args(argv)

    _load_dotenv()
    datasets = load_datasets(args.config)
    if args.only:
        unknown = set(args.only) - {d.key for d in datasets}
        if unknown:
            ap.error(f"không có bộ: {sorted(unknown)}")
        datasets = [d for d in datasets if d.key in args.only]
    out_root = hf_dir_from_config(args.config)

    if args.resolve:
        return _resolve(datasets)

    if args.inspect:
        for ds in datasets:
            if not (out_root / ds.revision / MANIFEST).exists() or not ds.revision:
                print(f"# {ds.key}  {ds.repo_id}: chưa tải, bỏ qua\n")
                continue
            print(inspect_dataset(ds, out_root), end="\n\n")
        return 0

    fs = _hf_fs()
    failed = []
    for ds in datasets:
        print(f"[{ds.key}] {ds.repo_id}@{ds.revision or '?'}")
        try:
            dest = download_dataset(ds, fs, out_root, force=args.force)
            print(f"  -> {dest.relative_to(ROOT) if dest.is_relative_to(ROOT) else dest}")
        except DownloadError as e:
            print(f"  LỖI: {e}", file=sys.stderr)
            failed.append(ds.key)
        except Exception as e:  # lỗi mạng, repo riêng tư, ... : báo rồi làm tiếp bộ khác
            print(f"  LỖI {type(e).__name__}: {e}", file=sys.stderr)
            failed.append(ds.key)
    if failed:
        print(f"Không tải được: {', '.join(failed)}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
