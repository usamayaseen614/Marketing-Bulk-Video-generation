"""Render the saved item plan and publish its files and audit log."""
from __future__ import annotations

import csv
from pathlib import Path

import config
from integrations import drive
from jobs import store
from packing import ZipWriter, verify
from video_transform import defaults, probe, render


def run(job: dict) -> dict:
    jid = job["id"]
    options = job["params"]
    for _ in range(max(1, config.RENDER_ATTEMPTS)):
        if not _render_items(jid, options):
            break
    drive_link, delivery_error = "", ""
    if options["delivery"] == "local":
        log = _manifest(jid, store.list_items(jid))
    else:
        drive.begin_run()
        drive.set_target(options.get("drive_folder"))
        try:
            root = drive.ensure_path([f"transform_{jid}"])
            drive_link = drive.folder_link(root)
            _publish_videos(jid, root, options)
            log = _manifest(jid, store.list_items(jid))
            drive.upload_verified(log, root, log.name)
        except Exception as exc:
            delivery_error = str(exc) or type(exc).__name__
            unpublished = [i["idx"] for i in store.list_items(jid)
                           if i["render_status"] == store.ITEM_DONE and i["upload_status"] == store.ITEM_PENDING]
            store.set_upload_status(jid, unpublished, store.ITEM_FAILED, error=delivery_error)
            log = _manifest(jid, store.list_items(jid))
        finally:
            drive.set_target(None)
    counts = store.item_counts(jid)
    result = dict(total=counts["total"], rendered=counts["rendered"], failed=counts["render_failed"],
                  uploaded=counts["uploaded"], upload_failed=counts["upload_failed"],
                  drive_link=drive_link, log_path=str(log))
    if delivery_error or counts["render_failed"] or counts["upload_failed"]:
        result["error"] = delivery_error or (
            f"{counts['render_failed']} render failures, {counts['upload_failed']} upload failures.")
    if not drive_link or delivery_error or counts["upload_failed"]:
        store.set_stage(jid, "packaging")
        archive = store.job_dir(jid) / "transformed_videos.zip"
        _pack(jid, archive, [i for i in store.list_items(jid) if i["render_status"] == store.ITEM_DONE], log)
        result["zip_path"] = str(archive)
        if delivery_error:
            result["upload_failures"] = 1
    return result


def _render_items(jid: str, options: dict) -> bool:
    assets = store.assets_dir(jid)
    media = {}
    retry = False
    for item in store.pending_render_items(jid):
        idx, meta = item["idx"], item["meta"]
        params = meta["params"]
        paths = {"inputs": meta["source"], "music": params["BGM_Track"]}
        try:
            for group, name in paths.items():
                remote = options.get(group, {}).get(name)
                if remote:
                    store.set_stage(jid, f"downloading {idx}/{options['total']}")
                    drive.download_file(remote["id"], assets / group / name, remote["size"])
            store.set_stage(jid, f"rendering {idx}/{options['total']}")
            source = assets / "inputs" / paths["inputs"]
            if source not in media:
                media[source] = probe(source)
            dest = store.videos_dir(jid) / item["name"]
            music = assets / "music" / paths["music"] if paths["music"] else None
            applied = render(source, dest, params, media[source], music)
            store.update_item(jid, idx, render_status=store.ITEM_DONE, render_error=None,
                              render_attempts=item["render_attempts"] + 1, meta=dict(meta, applied=applied),
                              upload_status=store.ITEM_SKIPPED if options["delivery"] == "local" else store.ITEM_PENDING)
        except Exception as exc:
            retry = item["render_attempts"] + 1 < config.RENDER_ATTEMPTS or retry
            store.update_item(jid, idx, render_status=store.ITEM_FAILED, render_error=str(exc),
                              render_attempts=item["render_attempts"] + 1)
    return retry


def _manifest(jid: str, items: list[dict]) -> Path:
    path = store.job_dir(jid) / "transform_log.csv"
    fields = ["Video", "Output_Path", "Variant", "Status", "Upload_Status", "Error",
              *defaults(), "Seed", "Chunk_Tempos", "Resolution", "FPS", "Applied_Trim_Start", "Applied_Trim_End"]
    with path.open("w", newline="", encoding="utf-8-sig") as f:
        writer = csv.DictWriter(f, fields)
        writer.writeheader()
        for i in items:
            meta = i["meta"]
            writer.writerow(dict(Video=meta["source"], Output_Path=i["name"], Variant=meta["variant"],
                                 Status=i["render_status"], Upload_Status=i["upload_status"],
                                 Error=i["render_error"] or i["upload_error"], **meta["params"],
                                 **meta.get("applied", {})))
    return path


def _pack(jid: str, path: Path, items: list[dict], log: Path | None = None) -> None:
    with ZipWriter(path) as archive:
        for item in items:
            archive.add(store.videos_dir(jid) / item["name"], item["name"])
        if log:
            archive.add(log)
    verify(path, expected_files=len(items) + int(log is not None), expected_bytes=archive.bytes)


def _publish_videos(jid: str, root: str, options: dict) -> None:
    items = store.list_items(jid)
    archives = options["delivery"] == "chunks"
    chunk = options["chunk_size"] if archives else 1
    folders = {Path("."): root}
    for offset in range(0, len(items), chunk):
        # Chunk membership follows the saved plan even if a failed render succeeds on resume.
        group = [i for i in items[offset:offset + chunk] if i["render_status"] == store.ITEM_DONE]
        pending = [i for i in group if i["upload_status"] != store.ITEM_DONE]
        if not pending:
            continue
        remaining = max(1, config.DRIVE_UPLOAD_ATTEMPTS) - min(i["upload_attempts"] for i in pending)
        if remaining <= 0:
            continue
        ids = [i["idx"] for i in group]
        store.set_stage(jid, f"uploading {min(offset + chunk, len(items))}/{len(items)}")
        parent = root
        if archives:
            path = store.job_dir(jid) / "packing" / f"transform_{offset//chunk+1:03d}.zip"
            _pack(jid, path, group)
        else:
            relative = Path(group[0]["name"])
            path = store.videos_dir(jid) / relative
        for _ in range(remaining):
            try:
                if not archives:
                    if relative.parent not in folders:
                        folders[relative.parent] = drive.ensure_path(relative.parent.parts, root)
                    parent = folders[relative.parent]
                response = drive.upload_verified(path, parent, path.name)
            except Exception as exc:
                store.set_upload_status(jid, ids, store.ITEM_FAILED, error=str(exc), count_attempt=True)
                if isinstance(exc, drive.QuotaExhausted) or drive.identities_spent():
                    raise
            else:
                store.set_upload_status(jid, ids, store.ITEM_DONE, drive_file_id=response["id"],
                                        drive_link=response.get("webViewLink"), count_attempt=True)
                break
        if archives:
            path.unlink()
