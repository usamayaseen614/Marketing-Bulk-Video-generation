"""Read operator sheets and plan reproducible, collision-free transform jobs."""
from __future__ import annotations

from collections import Counter, defaultdict
import csv
from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation
import io
from pathlib import PurePosixPath
import random
from typing import Iterable

from openpyxl import Workbook, load_workbook
from openpyxl.styles import Font, PatternFill
from openpyxl.utils import get_column_letter

from excel_compat import normalize_xlsx
from integrations.drive import safe_name, unique_paths
from video_transform import CHOICES, NUMBERS, defaults, parse_value, sample, validate_crop

COLUMNS = ("Video", "Variants", "Output_Name", *defaults())


def template(videos: Iterable[str]) -> bytes:
    book = Workbook()
    ws = book.active
    ws.title = "Videos"
    ws.append(COLUMNS)
    for path in videos:
        ws.append([path])
        ws.cell(ws.max_row, 1).data_type = "s"
    # Excel otherwise turns a typed 9:16 into a time before the sheet is uploaded.
    ws.column_dimensions[get_column_letter(COLUMNS.index("Output_Aspect") + 1)].number_format = "@"
    ws.freeze_panes = "B2"
    ws.auto_filter.ref = ws.dimensions
    guide = book.create_sheet("Guide")
    guide.append(["Column / 列", "Values / 取值"])
    for key in COLUMNS:
        if key in NUMBERS:
            spec = NUMBERS[key]
            hint = f"{spec.low:g} … {spec.high:g}  (default / 默认 {spec.default:g})"
        elif key in CHOICES:
            hint = ", ".join(CHOICES[key])
        else:
            hint = {"Video": "Relative path or unique filename / 相对路径或唯一文件名",
                    "Variants": "Blank = 1 / 留空生成 1 个版本",
                    "Output_Name": "Optional filename / 可选输出文件名",
                    "BGM_Track": "Track path or filename / 音轨路径或文件名"}.get(key, "true / false")
        guide.append([key, hint])
    guide.append(["105~120, 105..120, 105-120", "Numeric range / 数值范围"])
    guide.append(["warm,cool", "Random choice per output / 每个输出随机选择"])
    guide.append(["Blank / 留空", "Use page settings / 使用页面设置"])
    for sheet in book:
        for cell in sheet[1]:
            cell.font = Font(bold=True, color="FFFFFF")
            cell.fill = PatternFill("solid", fgColor="234E70")
            sheet.column_dimensions[cell.column_letter].width = max(18, len(cell.value) + 3)
    ws.column_dimensions["A"].width = 42
    guide.column_dimensions["A"].width = 30
    guide.column_dimensions["B"].width = 78
    buffer = io.BytesIO()
    book.save(buffer)
    return buffer.getvalue()


def read_sheet(data: bytes, filename: str) -> list[dict]:
    if filename.lower().endswith(".csv"):
        rows = csv.reader(io.StringIO(data.decode("utf-8-sig"), newline=""), strict=True)
        return _read_rows(rows)
    book = load_workbook(io.BytesIO(normalize_xlsx(data)), read_only=True)
    try:
        return _read_rows(book.worksheets[0].values)
    finally:
        book.close()


def _read_rows(rows: Iterable) -> list[dict]:
    rows = iter(rows)
    known = {key.casefold(): key for key in COLUMNS}
    header = [str(k or "").strip() for k in next(rows, ())]
    keys = [known.get(k.casefold(), k) for k in header]
    if "Video" not in keys:
        raise ValueError("A Video column is required.")
    unknown = [k for k in keys if k and k not in COLUMNS]
    if unknown or any(n > 1 for k, n in Counter(keys).items() if k):
        raise ValueError(f"Unknown or repeated columns: {', '.join(unknown or keys)}")
    result = []
    for line, values in enumerate(rows, 2):
        if any(v is not None and str(v).strip() for v in values):
            result.append(dict(zip(keys, values), _row=line))
    return result


class PathIndex:
    def __init__(self, paths: Iterable[str]):
        self.exact = defaultdict(list)
        self.stems = defaultdict(list)
        self.names = defaultdict(list)
        self.short = defaultdict(list)
        for path in paths:
            p = PurePosixPath(path.casefold())
            self.exact[str(p)].append(path)
            self.stems[str(p.with_suffix(""))].append(path)
            self.names[p.name].append(path)
            self.short[p.stem].append(path)

    def match(self, value: str) -> str:
        key = value.strip().replace("\\", "/").casefold()
        for index in (self.exact, self.stems, self.names, self.short):
            matches = index.get(key)
            if matches:
                if len(matches) == 1:
                    return matches[0]
                raise ValueError("Ambiguous filename. Use a relative path.")
        raise ValueError("File not found.")


@dataclass
class Task:
    source: str
    output: str
    variant: int
    settings: dict


@dataclass
class Plan:
    tasks: list[Task] = field(default_factory=list)
    matched: set[str] = field(default_factory=set)
    warnings: list[tuple] = field(default_factory=list)


def expand(videos: list[str], global_settings: dict, variants: int, rows: list[dict] | None,
           include_unlisted: bool = False, flatten: bool = False, tracks: Iterable[str] = ()) -> Plan:
    plan = Plan()
    validate_crop(global_settings)
    index = PathIndex(videos)
    music = PathIndex(tracks)
    groups = []
    for row in rows or []:
        video = str(row["Video"]) if row.get("Video") is not None else ""
        try:
            source = index.match(video)
        except ValueError as exc:
            plan.warnings.append((row["_row"], "Video", video, str(exc)))
            continue
        plan.matched.add(source)
        settings = dict(global_settings)
        count = 1
        valid = True
        for key, raw in row.items():
            if raw is None or not str(raw).strip() or key in ("Video", "Output_Name", "_row", ""):
                continue
            try:
                if key == "Variants":
                    count = _variant_count(raw)
                else:
                    value = parse_value(key, raw)
                    settings[key] = music.match(value) if key == "BGM_Track" else value
            except ValueError as exc:
                valid = False
                plan.warnings.append((row["_row"], key, str(raw), str(exc)))
        try:
            validate_crop(settings)
        except ValueError as exc:
            valid = False
            plan.warnings.append((row["_row"], "Crop", video, str(exc)))
        if valid:
            groups.append((source, str(row.get("Output_Name") or "").strip(), settings, count))
    if rows is None or include_unlisted:
        groups.extend((path, "", global_settings, variants) for path in videos if path not in plan.matched)
    totals = Counter()
    for source, _, _, count in groups:
        totals[source] += count
    indices = Counter()
    for source, custom, settings, count in groups:
        path = PurePosixPath(source)
        if custom.lower().endswith(".mp4"):
            custom = custom[:-4]
        stem = safe_name(custom or path.stem)
        for row_variant in range(1, count + 1):
            indices[source] += 1
            variant = indices[source]
            suffix_index, total = (row_variant, count) if custom else (variant, totals[source])
            name = (f"{stem}_v{suffix_index:02d}" if total > 1 else stem) + ".mp4"
            output = name if flatten else str(path.parent / name)
            plan.tasks.append(Task(source, output, variant, settings))
    for task, unique in zip(plan.tasks, unique_paths(t.output for t in plan.tasks)):
        task.output = unique
    return plan


def _variant_count(raw: object) -> int:
    try:
        value = Decimal(str(raw).strip())
    except InvalidOperation as exc:
        raise ValueError("Expected a positive integer.") from exc
    if not value.is_finite() or value <= 0 or value != value.to_integral_value():
        raise ValueError("Expected a positive integer.")
    return int(value)


def job_items(tasks: Iterable[Task], seed: str | int, tracks: list[str]) -> Iterable[dict]:
    """Deal only unpinned music requests from the shuffled deck."""
    rng = random.Random(seed)
    deck = []
    for i, task in enumerate(tasks, 1):
        params = sample(task.settings, rng.randrange(2**53))
        if params["Audio_Mode"] in ("mix_bgm", "replace_bgm"):
            if not params["BGM_Track"]:
                if not tracks:
                    raise ValueError("Select a music track.")
                if not deck:
                    deck = list(tracks)
                    rng.shuffle(deck)
                params["BGM_Track"] = deck.pop()
        else:
            params["BGM_Track"] = ""
        yield {"idx": i, "name": task.output, "meta": {
            "source": task.source, "variant": task.variant, "params": params}}
