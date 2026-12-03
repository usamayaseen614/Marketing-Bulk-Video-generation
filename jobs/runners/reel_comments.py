"""Record each submitted post in the Android Instagram app."""
import time
from pathlib import Path
from tempfile import TemporaryDirectory

import results
from jobs import reel_device, store


def run(job):
    job_id = job["id"]
    started = time.monotonic()
    root = store.make_job_dirs(job_id)
    videos = store.videos_dir(job_id)
    items = store.list_items(job_id)
    for item in items:
        idx, code = item["idx"], item["meta"]["code"]
        dest = videos / item["name"]
        if item["render_status"] == store.ITEM_DONE and dest.is_file():
            continue
        store.set_stage(job_id, f"rendering {idx}/{len(items)}")
        try:
            if not code:
                raise ValueError("Invalid Instagram Reel link")
            with TemporaryDirectory(dir=store.work_dir(job_id)) as tmp:
                work = Path(tmp)
                reel_device.record(code, job["params"].get("seconds", 175),
                                   job["params"].get("crop_controls", True), work)
                (work / "rendered.mp4").replace(dest)
        except Exception as exc:  # Each submitted link has its own outcome.
            store.update_item(job_id, idx, render_status=store.ITEM_FAILED, render_error=str(exc))
        else:
            store.update_item(job_id, idx, render_status=store.ITEM_DONE, render_error=None)

    records = []
    for item in store.list_items(job_id):
        record = results.record_from_item(item)
        if not record["ok"]:
            meta = item["meta"]
            record["error"] = f"{meta['source']} · {meta['url']} · {record['error']}"
        records.append(record)
    count = sum(row["ok"] for row in records)
    if not count:
        if all(item["render_error"] == reel_device.AUTH_ERROR for item in store.list_items(job_id)):
            raise RuntimeError(reel_device.AUTH_ERROR)
        raise RuntimeError("No Reel videos were generated. See the errors for each link.")
    log = results.write_render_log(root / "render_log.txt", records)
    bundle = results.package_zip(root / "reel-comments.zip", videos, records, log)
    return {"rendered": count, "total": len(records), "failed": len(records) - count,
            "elapsed": time.monotonic() - started, "zip_path": str(bundle),
            "batch_warnings": results.failure_summary(records)}
