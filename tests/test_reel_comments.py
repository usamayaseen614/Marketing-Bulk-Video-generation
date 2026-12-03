"""Exercise the Reel link import and durable batch results without contacting Instagram."""
import io
import os
from pathlib import Path
import sys
import tempfile
import zipfile

from openpyxl import Workbook

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
os.environ["BVG_IGNORE_DOTENV"] = "1"

with tempfile.TemporaryDirectory() as tmp:
    os.environ["BVG_JOBS_ROOT"] = tmp
    from jobs import reel_inputs, store, worker

    url = "https://www.instagram.com/reel/DgZ7RTaNnHQ/?utm_source=test"
    workbook = Workbook()
    sheet = workbook.active
    sheet.title = "Batch"
    sheet.append(["Note", "链接"])
    sheet.append(["Malformed", "https://[bad"])
    sheet.append(["Valid", "Open Reel"])
    sheet["B3"].hyperlink = url
    sheet.append(["Different website", "https://example.org/reel/DgZ7RTaNnHQ/"])
    data = io.BytesIO()
    workbook.save(data)
    data.seek(0)
    items = reel_inputs.job_items(reel_inputs.workbook_rows(data))
    assert [row["meta"]["code"] for row in items] == ["", "DgZ7RTaNnHQ", ""]
    assert items[1]["meta"] == {"source": "Batch!B3", "url": url, "code": "DgZ7RTaNnHQ"}
    assert not reel_inputs.reel_code("https://www.instagram.com/reels/audio/123456/")
    assert reel_inputs.job_items([("1", url)])[0]["meta"]["code"] == "DgZ7RTaNnHQ"

    assert reel_inputs.reel_code("https://instagram.com/p/DgZ7RTaNnHQ/") == "DgZ7RTaNnHQ"
    store.init_db()
    job_id = store.create_job(store.KIND_REEL_COMMENTS, params={"crop_controls": True}, items=items)
    store.make_job_dirs(job_id)
    # A completed row from a previous worker run should be bundled on resume.
    dest = store.videos_dir(job_id) / items[1]["name"]
    dest.write_bytes(b"completed row")
    store.update_item(job_id, 2, render_status=store.ITEM_DONE)
    worker.run_job(store.claim_next_job())
    job = store.get_job(job_id)
    assert job["status"] == store.STATUS_SUCCEEDED, job["error"]
    assert [i["render_status"] for i in store.list_items(job_id)] == [
        store.ITEM_FAILED, store.ITEM_DONE, store.ITEM_FAILED]
    with zipfile.ZipFile(job["result"]["zip_path"]) as archive:
        assert archive.read(dest.name) == dest.read_bytes()
        assert b"Batch!B2" in archive.read("render_log.txt")

    bad = store.create_job(store.KIND_REEL_COMMENTS, items=items[:1])
    worker.run_job(store.claim_next_job())
    assert store.get_job(bad)["status"] == store.STATUS_FAILED
    assert store.list_items(bad)[0]["render_error"] == "Invalid Instagram Reel link"

print("Reel workbook, per-link failures, resumed downloads and ZIP passed")
