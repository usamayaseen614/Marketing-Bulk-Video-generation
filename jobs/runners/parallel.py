"""Shared worker pools for transform and social post jobs."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from queue import SimpleQueue
from threading import Event, Lock

import config
from integrations import drive
from jobs import store


def run(items, workers, consume, stop=None):
    """Give each thread a stream of rows so it can reuse thread-bound resources."""
    count = min(workers, len(items))
    if not count:
        return
    queue = SimpleQueue()
    for item in items:
        queue.put(item)
    for _ in range(count):
        queue.put(None)
    aborted = Event()

    def rows():
        for item in iter(queue.get, None):
            if aborted.is_set() or (stop and stop.exists()):
                return
            yield item

    def worker():
        try:
            consume(rows())
        except BaseException:
            aborted.set()
            raise

    with ThreadPoolExecutor(max_workers=count) as pool:
        futures = [pool.submit(worker) for _ in range(count)]
        for future in futures:
            future.result()


@contextmanager
def assets(jid, remote):
    """Download and probe each shared asset once per pass, before any variant uses it."""
    root = store.assets_dir(jid)
    pending = {}
    lock = Lock()

    def prepare(group, name, path, probe):
        entry = remote.get(group, {}).get(name)
        if entry:
            drive.download_file(entry["id"], path, entry["size"])
        return probe(path) if probe else path

    def get(group, name, probe=None):
        path = root / group / name
        with lock:
            if path not in pending:
                pending[path] = pool.submit(prepare, group, name, path, probe)
            future = pending[path]
        return future.result()

    with ThreadPoolExecutor(max_workers=max(1, config.DRIVE_DOWNLOAD_CONCURRENCY)) as pool:
        yield get


def publish(jid, options, upload, stop=None):
    items = store.list_items(jid)
    size = options["chunk_size"] if options["delivery"] == "chunks" else 1
    groups = []
    # Archive boundaries must stay fixed when a previously failed row succeeds.
    for offset in range(0, len(items), size):
        group = [i for i in items[offset:offset + size] if i["render_status"] == store.ITEM_DONE]
        if any(i["upload_status"] != store.ITEM_DONE for i in group):
            groups.append((offset // size + 1, group))

    def consume(rows):
        drive.set_target(options.get("drive_folder"))
        for number, group in rows:
            upload(number, group)

    if groups:
        store.set_stage(jid, "uploading")
        run(groups, max(1, config.DRIVE_UPLOAD_CONCURRENCY), consume, stop)
