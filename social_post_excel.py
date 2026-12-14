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

from excel_compat import normalize_xlsx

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
    book = load_workbook(BytesIO(normalize_xlsx(data)), read_only=True, data_only=True)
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


def workbook(title, columns, rows, hints=None, guide_rows=None, text_columns=()):
    book = Workbook()
    sheet = book.active
    sheet.title = title
    sheet.append(list(columns))
    for row in rows:
        sheet.append([row.get(k.replace(" ", "")) for k in columns])
    for col_name in text_columns:
        if col_name in columns:
            sheet.column_dimensions[get_column_letter(columns.index(col_name) + 1)].number_format = "@"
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
    sheet.auto_filter.ref = sheet.dimensions
    if guide_rows:
        guide = book.create_sheet("Guide")
        guide.append(["Column / 列", "Description & Values / 说明与取值", "Example / 示例"])
        for entry in guide_rows:
            guide.append(list(entry))
        for cell in guide[1]:
            cell.font = Font(bold=True, color="FFFFFF")
            cell.fill = PatternFill("solid", fgColor="31475E")
        for row in guide.iter_rows(min_row=2):
            for cell in row:
                cell.alignment = Alignment(vertical="top", wrap_text=True)
        guide.freeze_panes = "A2"
        guide.column_dimensions["A"].width = 28
        guide.column_dimensions["B"].width = 64
        guide.column_dimensions["C"].width = 44
    out = BytesIO()
    book.save(out)
    return out.getvalue()


_POST_GUIDE_DETAILS = {
    "post": (
        "Required. Main post text body / 必填，帖子正文内容",
        SAMPLE["post"],
    ),
    "comment 1": (
        "Optional first comment. Leave blank to hide / 可选，第 1 条评论；留空则不显示",
        SAMPLE["comment1"],
    ),
    "comment 2": (
        "Optional. In reddit_highlight, replies to comment 1 when present / 可选；高亮模板中如有评论 1，则作为其子回复",
        SAMPLE["comment2"],
    ),
    "platform": (
        "x, instagram, reddit, or reddit_highlight (aliases: reddit2, reddit_qa). Blank uses page settings."
        " / 平台可留空以使用页面设置；高亮回复模板也可填 reddit2 或 reddit_qa",
        "reddit_highlight",
    ),
    "theme": (
        "dark or light (blank = page setting) / 主题：dark（暗黑）或 light（浅色）",
        "dark",
    ),
    "orientation": (
        "Video orientation: portrait, landscape, 9:16, or 16:9 / 视频方向：portrait / landscape / 9:16 / 16:9",
        "portrait",
    ),
    "subreddit": (
        "Community for reddit and reddit_highlight. Blank uses the subreddit pool."
        " / 两种 Reddit 模板的子版块名，留空使用页面的子版块池",
        "nostalgia",
    ),
    "post_title": (
        "Optional headline above post. If blank, reddit shows post as body and reddit_highlight shows it as headline."
        " / 可选标题；留空时，普通 Reddit 模板将 post 显示为正文，高亮模板将其显示为标题",
        "What do you remember about your first teddy bear?",
    ),
    "post_image": (
        "Instagram photo filename from post image pool (blank = pool/text card) / Instagram 配图文件名（留空用图池或纯文卡片）",
        "teddy_bear.jpg",
    ),
    "duration": (
        "Video duration in seconds (blank = page setting) / 视频时长（秒，留空使用页面设置）",
        "6.5",
    ),
    "bgm_file": (
        "Audio or video filename from soundtrack pool / 背景音乐文件名（支持音频或视频自动抽音轨）",
        "viral_track.mp3",
    ),
    "output_name": (
        "Optional custom output filename stem (without extension) / 可选自定义输出文件名（不含后缀）",
        "plushie_post_01",
    ),
    "publish_title": (
        "Optional publishing title passed through to manifest.csv / 可选发布标题，透传记录至 manifest.csv",
        "Childhood keepsakes",
    ),
    "publish_tags": (
        "Optional publishing hashtags passed through to manifest.csv / 可选发布标签，透传记录至 manifest.csv",
        "#nostalgia #plushies",
    ),
}

_SLOT_LABELS = {
    "post": ("Post author", "发帖人"),
    "comment1": ("Comment 1 author", "评论 1 作者"),
    "comment2": ("Comment 2 author", "评论 2 作者"),
}

_METRIC_GUIDE = {
    "post_views": ("Post views count (number, shorthand, or min-max range) / 帖子浏览量（整数、简写或范围）", "98.9K"),
    "post_likes": ("Post likes/upvotes count (number, shorthand, or range) / 帖子点赞数（整数、简写或范围）", "32000-38900"),
    "post_comments": ("Post comments/replies count / 帖子评论数（整数、简写或范围）", "4.6K"),
    "post_reposts": ("Post reposts count (X / IG) / 帖子转发数（整数、简写或范围）", "910"),
    "post_bookmarks": ("Post bookmarks count (X) / 帖子收藏数（整数、简写或范围）", "3.2K"),
    "comment1_likes": ("Comment 1 likes/upvotes count / 评论 1 点赞数（整数、简写或范围）", "100-1800"),
    "comment2_likes": ("Comment 2 likes/upvotes count / 评论 2 点赞数（整数、简写或范围）", "50-900"),
    "comment1_replies": ("Comment 1 replies count (X) / 评论 1 回复数（整数、简写或范围）", "3-50"),
    "comment2_replies": ("Comment 2 replies count (X) / 评论 2 回复数（整数、简写或范围）", "0-30"),
}


def _guide_entry(column):
    if column in _POST_GUIDE_DETAILS:
        return (column, *_POST_GUIDE_DETAILS[column])
    if column in _METRIC_GUIDE:
        return (column, *_METRIC_GUIDE[column])
    for slot, (en_role, zh_role) in _SLOT_LABELS.items():
        if column == f"{slot}_account":
            return (
                column,
                f"{en_role}: account pool ID, handle, or display name (case-insensitive) / {zh_role}：账号池 ID、Handle 或昵称（忽略大小写）",
                "post_author" if slot == "post" else f"{slot}_user",
            )
        if column == f"{slot}_name":
            return (
                column,
                f"{en_role}: override display name / {zh_role}：覆盖显示昵称",
                SAMPLE.get(f"{slot}_name", "Reader"),
            )
        if column == f"{slot}_handle":
            return (
                column,
                f"{en_role}: override handle/UID (without @ or u/) / {zh_role}：覆盖账号 Handle（无需带 @ 或 u/）",
                SAMPLE.get(f"{slot}_handle", "reader_handle"),
            )
        if column == f"{slot}_avatar":
            return (
                column,
                f"{en_role}: filename in avatar image pool (full relative path if duplicated) / {zh_role}：头像池中的文件名（重名时填相对路径）",
                f"{slot}_avatar.jpg",
            )
        if column == f"{slot}_verified":
            return (
                column,
                f"{en_role}: verified blue badge (yes/no, true/false, 1/0) / {zh_role}：是否显示蓝标认证（yes/no、true/false、1/0）",
                "yes" if slot == "post" else "no",
            )
        if column == f"{slot}_time":
            if slot == "post":
                return (
                    column,
                    "Post publish time: fixed text, date/date range, or relative time / 帖子发布时间：固定文本、日期/日期范围或相对时间",
                    "10:57 AM · Aug 21, 2026  /  2026-08-01..2026-08-21  /  4h",
                )
            return (
                column,
                f"{en_role}: relative time or range (e.g. 7m, 2h, 1h-3h) / {zh_role}：相对时间或范围（如 7m、2h、1h-3h）",
                "7m" if slot == "comment1" else "1h-3h",
            )
    return (column, "Optional override / 可选覆盖参数", "")


def template():
    hints = dict.fromkeys(METRICS, "Enter a whole number, shorthand such as 38.9K, or a range such as 10000-50000.")
    for slot in SLOTS:
        hints[slot + "_account"] = "Account pool ID, handle or display name. Matching ignores case."
        hints[slot + "_avatar"] = "Filename in the avatar image pool. Use the full relative path for duplicate filenames."
        hints[slot + "_time"] = "Examples: 7m, 1h-3h, 10:57 AM · Aug 21, 2026, or 2026-08-01..2026-08-21."
    for column in ("platform", "subreddit", "post_title"):
        hints[column] = _POST_GUIDE_DETAILS[column][0]
    hints.update(theme="dark or light",
                 orientation="portrait, landscape, 9:16, or 16:9", duration="Video length in seconds.",
                 post_image="Instagram photo filename. Leave blank to use the image pool or a text card.",
                 bgm_file="Audio or video filename from the soundtrack pool.")
    guide_rows = [_guide_entry(col) for col in COLUMNS]
    guide_rows.extend([
        (
            "Blank / 留空",
            "Leave optional columns blank to use the page settings and active account pool / 可选列留空即自动使用页面配置与所选账号池",
            "Minimal 3 columns: post, comment 1, comment 2",
        ),
        (
            "Numeric range / 数值范围",
            "Engagement counts accept whole numbers, K/M/B shorthand, or min-max ranges / 互动数支持整数、K/M/B 简写或 min-max 区间",
            "38.9K  /  10000-50000",
        ),
        (
            "Time range / 时间范围",
            "Use .. for date ranges and - for relative time ranges / 日期范围用 .. 连接，相对时间范围用 - 连接",
            "2026-08-01..2026-08-21  /  15m-2h",
        ),
    ])
    return workbook("Posts", COLUMNS, [], hints, guide_rows=guide_rows, text_columns=("orientation",))
