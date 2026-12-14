from io import BytesIO
import re
from zipfile import ZipFile

from openpyxl import Workbook, load_workbook
from openpyxl.styles import PatternFill

from excel_compat import normalize_xlsx
from text_grids import check_uploads, read_grid
from video_generator import CTA_CAPTION_ROLE


def test_tencent_cta_upload(tmp_path):
    book = Workbook()
    book.active.append(["promo.mp4"])
    book.active.append(["第一行\nSecond line 🧸"])
    book.active["A2"].fill = PatternFill("solid", fgColor="FF123456")
    book.create_sheet("Other")["A1"] = "=1+2"
    original = BytesIO()
    book.save(original)
    assert normalize_xlsx(original.getvalue()) == original.getvalue()

    # Reproduce the empty default fill emitted by Tencent Docs.
    upload = BytesIO()
    with ZipFile(original) as source, ZipFile(upload, "w") as target:
        for name in source.namelist():
            data = source.read(name)
            if name == "xl/styles.xml":
                data, count = re.subn(rb"<fill><patternFill\s*/></fill>", b"<fill/>", data)
                assert count == 1
            target.writestr(name, data)

    _, resolved, errors = check_uploads({CTA_CAPTION_ROLE: upload}, ["promo.mp4"], 1)
    assert not errors
    assert resolved[CTA_CAPTION_ROLE]["0"] == ["第一行\nSecond line 🧸"]

    path = tmp_path / "cta.xlsx"
    path.write_bytes(upload.getvalue())
    assert read_grid(path, CTA_CAPTION_ROLE).values["promo.mp4"] == ["第一行\nSecond line 🧸"]
    assert path.read_bytes() == upload.getvalue()

    fixed = load_workbook(BytesIO(normalize_xlsx(upload.getvalue())))
    assert fixed.active["A2"].fill.fgColor.rgb == "FF123456"
    assert fixed["Other"]["A1"].value == "=1+2"
