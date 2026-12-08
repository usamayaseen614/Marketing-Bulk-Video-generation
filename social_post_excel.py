"""Read social-post worksheets and build the downloadable import templates."""
from __future__ import annotations

import csv
from datetime import date, datetime, time, timedelta
from io import BytesIO, StringIO
import re

from openpyxl import Workbook, load_workbook
from openpyxl.comments import Comment
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter

SLOTS = ("post", "comment1", "comment2")
METRICS = ("post_views", "post_likes", "post_comments", "post_reposts", "post_bookmarks",
           "comment1_likes", "comment2_likes", "comment1_replies", "comment2_replies")
COLUMNS = ("post", "comment 1", "comment 2", "platform", "theme", "orientation", "subreddit",
           "post_title", "post_image", *(s + "_account" for s in SLOTS),
           *(f"{s}_{field}" for s in SLOTS for field in ("name", "handle", "avatar", "verified")),
           *METRICS, "post_time", "comment1_time", "comment2_time", "duration", "bgm_file",
           "output_name", "publish_title", "publish_tags")
SAMPLE = dict(post="Found my childhood bear in the attic today. Still has the patch my mom sewed on his paw. 🧸",
              comment1="That patch is part of the story now.", comment2="Mine still sits on my bookshelf!",
              post_name="Post Author", post_handle="post_author", post_verified="yes",
              comment1_name="First Reader", comment1_handle="first_reader",
              comment2_name="Second Reader", comment2_handle="second_reader")


class InputError(ValueError):
    """Keep the template and its arguments available for UI translation."""
    def __init__(self, message, *values):
        self.message = message
        self.values = values
        super().__init__(message.format(*values))


def read_table(data: bytes, filename: str, columns, required) -> list[dict]:
    if filename.lower().endswith(".csv"):
        values = csv.reader(StringIO(data.decode("utf-8-sig")))
        return _records(values, columns, required)
    book = load_workbook(BytesIO(data), read_only=True, data_only=True)
    try:
        return _records(book.worksheets[0].values, columns, required)
    finally:
        book.close()


def _records(values, columns, required):
    aliases = {re.sub(r"[\s_]+", "", k.casefold()): k.replace(" ", "") for k in columns}
    keys = [aliases.get(re.sub(r"[\s_]+", "", str(v).casefold())) for v in next(values, ())]
    for key in required:
        if key not in keys:
            raise InputError("Missing column: {0}", key)
    known = [k for k in keys if k]
    if len(known) != len(set(known)):
        raise InputError("Two columns have the same header.")
    result = []
    for line, row in enumerate(values, 2):
        record = {key: _cell(key, value) for key, value in zip(keys, row) if key and value is not None}
        if any(record.values()):
            result.append(dict(record, _row=line))
    return result


def _cell(key, value):
    # Excel commonly stores a typed aspect ratio or hh:mm:ss duration as a clock time.
    if isinstance(value, time) and key == "orientation":
        return f"{value.hour}:{value.minute}"
    if key == "duration":
        if isinstance(value, time):
            value = timedelta(hours=value.hour, minutes=value.minute, seconds=value.second, microseconds=value.microsecond)
        if isinstance(value, timedelta):
            value = value.total_seconds()
    if isinstance(value, datetime):
        return value.strftime("%I:%M %p · %b %d, %Y").lstrip("0")
    if isinstance(value, time):
        return value.strftime("%I:%M %p").lstrip("0")
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    return str(value).strip()


def read_sheet(data, filename="posts.xlsx"):
    return [row for row in read_table(data, filename, COLUMNS, ("post",)) if row.get("post")]


def workbook(title, columns, rows, hints=None):
    book = Workbook()
    sheet = book.active
    sheet.title = title
    sheet.append(list(columns))
    for row in rows:
        sheet.append([row.get(k.replace(" ", "")) for k in columns])
    for cell in sheet[1]:
        if hints and cell.value in hints:
            cell.comment = Comment(hints[cell.value], "Social Post Generator")
        cell.font = Font(bold=True, color="FFFFFF")
        cell.fill = PatternFill("solid", fgColor="31475E")
        sheet.column_dimensions[get_column_letter(cell.column)].width = (
            48 if cell.value in ("post", "comment 1", "comment 2") else max(18, len(cell.value) + 3))
    for row in sheet.iter_rows(min_row=2):
        for cell in row:
            cell.alignment = Alignment(vertical="top", wrap_text=True)
        sheet.row_dimensions[row[0].row].height = 54
    sheet.freeze_panes = "B2"
    out = BytesIO()
    book.save(out)
    return out.getvalue()


def template():
    hints = dict.fromkeys(METRICS, "Enter a whole number, shorthand such as 38.9K, or a range such as 10000-50000.")
    for slot in SLOTS:
        hints[slot + "_account"] = "Account pool ID, handle or display name. Matching ignores case."
        hints[slot + "_avatar"] = "Filename in the avatar image pool. Use the full relative path for duplicate filenames."
        hints[slot + "_time"] = "Examples: 7m, 1h-3h, 10:57 AM · Aug 21, 2026, or 2026-08-01..2026-08-21."
    hints.update(platform="x, instagram, or reddit", theme="dark or light",
                 orientation="portrait, landscape, 9:16, or 16:9", duration="Video length in seconds.",
                 post_image="Instagram photo filename. Leave blank to use the image pool or a text card.",
                 bgm_file="Audio or video filename from the soundtrack pool.")
    return workbook("Posts", COLUMNS, [dict(SAMPLE, platform="x", post_views="98.9K",
                    post_likes="32000-38900", post_time="10:57 AM · Aug 21, 2026",
                    publish_title="Childhood keepsakes", publish_tags="#nostalgia #plushies"),
                    dict(post="Which keepsake has traveled the farthest with you?", platform="reddit",
                         subreddit="nostalgia", post_name="Post Author", post_handle="post_author",
                         orientation="landscape", theme="light", post_title="A question for collectors")], hints)
