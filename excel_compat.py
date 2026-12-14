"""Compatibility fixes for uploaded Excel workbooks."""

import re
from io import BytesIO
from zipfile import ZIP_DEFLATED, ZipFile


def normalize_xlsx(data: bytes) -> bytes:
    """Make Tencent Docs' empty fills readable without changing style indices."""
    with ZipFile(BytesIO(data)) as source:
        if "xl/styles.xml" not in source.namelist():
            return data
        styles = source.read("xl/styles.xml")
        # Removing a fill would shift every later fillId in the workbook.
        fixed = re.sub(rb"<fill\s*/>", b'<fill><patternFill patternType="none"/></fill>', styles)
        if fixed == styles:
            return data

        output = BytesIO()
        with ZipFile(output, "w", ZIP_DEFLATED) as target:
            for name in source.namelist():
                target.writestr(name, fixed if name == "xl/styles.xml" else source.read(name))
        return output.getvalue()
