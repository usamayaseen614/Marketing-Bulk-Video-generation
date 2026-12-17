"""Stage, render and deliver a saved batch of post fragments."""
from contextlib import ExitStack
import csv

import config
from integrations import drive
from jobs import store
from packing import ZipWriter, verify
from social_post_assets import stage
from social_post_excel import SLOTS, METRICS
from social_post_renderer import screenshots, video_frame, encode, audio_timing


def enqueue(items, pools, settings, label):
    jid = store.new_job_id()
    store.make_job_dirs(jid)
    try:
        remote = stage(items, pools, store.assets_dir(jid), defer_drive=True)
        return store.create_job(store.KIND_SOCIAL_POST, dict(settings, remote=remote, total=len(items)),
                                label=label, notify_email=settings["email"], items=items, job_id=jid)
    except Exception:
        store.cleanup_job_dir(jid)
        raise


def run(job):
    jid, options = job["id"], job["params"]
    stop = store.job_dir(jid) / "cancel_requested"
    with ExitStack() as stack:
        capture = None
        for _ in range(max(1, config.RENDER_ATTEMPTS)):
            pending = store.pending_render_items(jid)
            if not pending or stop.exists():
                break
            if capture is None:
                capture = stack.enter_context(screenshots())
            for item in pending:
                if stop.exists():
                    break
                _render(jid, item, options, capture)
    link, error = "", ""
    if options["delivery"] != "local" and not stop.exists():
        drive.begin_run()
        drive.set_target(options["drive_folder"])
        try:
            root = drive.ensure_path([f"social_posts_{jid}"])
            link = drive.folder_link(root)
            _publish(jid, options, root, stop)
            manifest = _manifest(jid)
            if not stop.exists():
                drive.upload_verified(manifest, root, manifest.name)
        except Exception as exc:
            error = str(exc)
            pending = [i["idx"] for i in store.list_items(jid) if i["render_status"] == store.ITEM_DONE
                       and i["upload_status"] != store.ITEM_DONE]
            store.set_upload_status(jid, pending, store.ITEM_FAILED, error=error)
        finally:
            drive.set_target(None)
    manifest = _manifest(jid)
    counts = store.item_counts(jid)
    result = dict(total=counts["total"], rendered=counts["rendered"], failed=counts["render_failed"],
                  uploaded=counts["uploaded"], upload_failed=counts["upload_failed"], log_path=str(manifest),
                  drive_link=link, cancelled=stop.exists())
    if error or result["failed"]:
        result["error"] = error or f"{result['failed']} render failures, {result['upload_failed']} upload failures."
    if error:
        result["upload_failures"] = 1
    if not link or error or result["cancelled"]:
        store.set_stage(jid, "packaging")
        archive = store.job_dir(jid) / "social_posts.zip"
        _pack(archive, _files(jid, store.list_items(jid)) + [manifest])
        result["zip_path"] = str(archive)
    return result


def _render(jid, item, options, capture):
    idx, m = item["idx"], item["meta"]
    assets, work = store.assets_dir(jid), store.work_dir(jid)
    try:
        _download_assets(jid, m, options["remote"])
        store.set_stage(jid, "rendering")
        outputs = store.videos_dir(jid)
        png = outputs / m["png"] if m["png"] else work / "post.png"
        mp4 = outputs / m["mp4"] if m["mp4"] else None
        needs_video = mp4 is not None and not mp4.is_file()
        if (m["png"] and not png.is_file()) or (not m["png"] and needs_video):
            capture(m, assets, work / "capture.png")
            (work / "capture.png").replace(png)
        if needs_video:
            frame = work / "frame.png"
            video_frame(png, m["orientation"], options["scale"]).save(frame)
            music = assets / "music" / m["bgm_file"] if m["bgm_file"] else None
            m["duration"] = encode(frame, work / "render.mp4", m, options, music)
            (work / "render.mp4").replace(mp4)
        elif mp4 and m["match_bgm"] and m["bgm_file"]:
            _, m["duration"] = audio_timing(assets / "music" / m["bgm_file"])
        store.update_item(jid, idx, meta=m, render_status=store.ITEM_DONE, render_error=None,
                          render_attempts=item["render_attempts"] + 1,
                          upload_status=store.ITEM_SKIPPED if options["delivery"] == "local" else store.ITEM_PENDING)
    except Exception as exc:
        store.update_item(jid, idx, render_status=store.ITEM_FAILED, render_error=str(exc),
                          render_attempts=item["render_attempts"] + 1)


def _download_assets(jid, meta, remote):
    refs = [("images", meta["post_image"]), ("music", meta["bgm_file"])]
    refs.extend(("avatars", p["avatar"].removeprefix("avatars/")) for p in meta["accounts"].values()
                if p["avatar"].startswith("avatars/"))
    for group, name in refs:
        entry = remote.get(group, {}).get(name)
        if entry:
            store.set_stage(jid, "downloading")
            drive.download_file(entry["id"], store.assets_dir(jid) / group / name, entry["size"])


def _manifest(jid):
    path = store.job_dir(jid) / "manifest.csv"
    fields = ["row_index", "png", "mp4", "platform", "theme", "orientation", "subreddit",
              *(s + "_account" for s in SLOTS), *METRICS, *(s + "_time" for s in SLOTS),
              "bgm_file", "duration", "status", "upload_status", "error", "publish_title", "publish_tags"]
    with path.open("w", newline="", encoding="utf-8-sig") as f:
        writer = csv.DictWriter(f, fields)
        writer.writeheader()
        for item in store.list_items(jid):
            m = item["meta"]
            row = {k: m[k] for k in fields if k in m}
            row.update(row_index=item["idx"], status=item["render_status"], upload_status=item["upload_status"],
                       error=item["render_error"] or item["upload_error"], **m["metrics"], **m["times"])
            row.update({s + "_account": p["handle"] for s, p in m["accounts"].items()})
            writer.writerow(row)
    return path


def _files(jid, items):
    return [store.videos_dir(jid) / item["meta"][ext] for item in items if item["render_status"] == store.ITEM_DONE
            for ext in ("png", "mp4") if item["meta"][ext]]


def _pack(path, files):
    with ZipWriter(path) as archive:
        for file in files:
            archive.add(file)
    verify(path, expected_files=len(files), expected_bytes=archive.bytes)


def _publish(jid, options, root, stop):
    items = store.list_items(jid)
    chunks = options["delivery"] == "chunks"
    size = options["chunk_size"] if chunks else 1
    for offset in range(0, len(items), size):
        if stop.exists():
            break
        group = [i for i in items[offset:offset + size] if i["render_status"] == store.ITEM_DONE]
        if all(i["upload_status"] == store.ITEM_DONE for i in group):
            continue
        store.set_stage(jid, f"uploading {min(offset + size, len(items))}/{len(items)}")
        paths = _files(jid, group)
        if chunks:
            archive = store.job_dir(jid) / "packing" / f"posts_{offset // size + 1:03d}.zip"
            _pack(archive, paths)
            response = drive.upload_verified(archive, root, archive.name)
            file_id = response["id"]
            archive.unlink()
        else:
            item = group[0]
            uploaded = item["meta"].setdefault("drive_files", {})
            for path in paths:
                if path.name not in uploaded:
                    uploaded[path.name] = drive.upload_verified(path, root, path.name)["id"]
                    store.update_item(jid, item["idx"], meta=item["meta"])
            file_id = uploaded[paths[0].name]
        store.set_upload_status(jid, [i["idx"] for i in group], store.ITEM_DONE,
                                drive_file_id=file_id, count_attempt=True)
