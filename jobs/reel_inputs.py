"""Turn pasted links or a workbook column into individually tracked job rows."""
import re
from urllib.parse import urlsplit

from openpyxl import load_workbook


def workbook_rows(upload):
    book = load_workbook(upload, read_only=False, data_only=True)
    try:
        sheet = book.active
        headings = {"url", "link", "reel", "reel url", "reel link", "video url",
                    "instagram url", "permalink", "链接", "视频链接", "reel 链接"}
        column, first = 1, 1
        for cell in sheet[1]:
            title = str(cell.value or "").strip().lower().replace("_", " ")
            if title in headings:
                column, first = cell.column, 2
                break
        for (cell,) in sheet.iter_rows(min_row=first, min_col=column, max_col=column):
            value = cell.hyperlink.target if cell.hyperlink and cell.hyperlink.target else cell.value
            if value is not None and str(value).strip():
                yield f"{sheet.title}!{cell.coordinate}", str(value).strip()
    finally:
        book.close()


def job_items(rows):
    items = []
    for location, value in rows:
        code = reel_code(value)
        idx = len(items) + 1
        items.append({"idx": idx, "name": f"{idx:04d}_{code}.mp4" if code else "",
                      "meta": {"source": location, "url": value, "code": code}})
    return items


def reel_code(value):
    try:
        url = urlsplit(value if "://" in value else "https://" + value)
        host = url.hostname
    except ValueError:
        return ""
    if url.scheme not in {"https", "http"} or host not in {
        "instagram.com", "www.instagram.com", "m.instagram.com", "instagr.am", "www.instagr.am"
    }:
        return ""
    match = re.fullmatch(r"(?:/[A-Za-z0-9_.]+)?/(?:reels?|p|tv)/([A-Za-z0-9_-]{5,})/?", url.path)
    return match[1] if match else ""
