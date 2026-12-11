"""Reusable local identities and avatar files, independent of job retention."""
from __future__ import annotations

import json
from contextlib import ExitStack, contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Lock
from uuid import uuid4

from PIL import Image, ImageOps
import config
from presets import _write_json
from social_post_assets import match_file
from social_post_excel import InputError, SLOTS, read_table, workbook

COLUMNS = ("display_name", "handle", "avatar_file", "verified", "group")
_index_lock = Lock()


def clean_handle(handle):
    return handle.strip().removeprefix("u/").lstrip("@")


def verified(value):
    token = str(value).strip().lower()
    if token in ("1", "yes", "true", "y"):
        return True
    if token in ("0", "no", "false", "n", ""):
        return False
    raise InputError("Invalid verified value: {0}", value)


class AccountPool:
    def __init__(self, root=None):
        self.root = Path(root) if root else config.JOBS_ROOT.parent / "social_accounts"
        self.index = self.root / "accounts.json"

    def records(self, group=None):
        records = json.loads(self.index.read_text("utf-8")) if self.index.exists() else []
        return [r for r in records if group is None or r["group"] == group]

    @contextmanager
    def _edit_records(self):
        # Streamlit sessions share this index. Read it after avatar staging so
        # a slow Drive import cannot overwrite edits made during the download.
        with _index_lock:
            records = self.records()
            yield records
            _unique(records)
            _write_json(self.index, records)

    def save(self, name, handle, group="default", badge=False, account_id=None, avatar=None, remove_avatar=False):
        record = _record(name, handle, group, badge, account_id or uuid4().hex)
        with ExitStack() as rollback:
            if avatar is not None:
                record["avatar_path"] = self._avatar(avatar, rollback)
            with self._edit_records() as records:
                old = next((r for r in records if r["id"] == account_id), None)
                if account_id and not old:
                    raise InputError("Account no longer exists.")
                if old:
                    records.remove(old)
                    if avatar is None and not remove_avatar:
                        record["avatar_path"] = old["avatar_path"]
                records.append(record)
            rollback.pop_all()
        if old and old["avatar_path"] and old["avatar_path"] != record["avatar_path"]:
            Path(old["avatar_path"]).unlink(missing_ok=True)
        return record

    def delete(self, account_id):
        with self._edit_records() as records:
            old = next((r for r in records if r["id"] == account_id), None)
            if old:
                records.remove(old)
        if old and old["avatar_path"]:
            Path(old["avatar_path"]).unlink(missing_ok=True)

    def _avatar(self, source, rollback):
        with Image.open(source) as image:
            thumb = ImageOps.fit(ImageOps.exif_transpose(image).convert("RGB"), (240, 240))
        path = self.root / "avatars" / (uuid4().hex + ".png")
        path.parent.mkdir(parents=True, exist_ok=True)
        rollback.callback(path.unlink, missing_ok=True)
        thumb.save(path)
        return str(path)

    def import_table(self, data, filename, avatars):
        rows = read_table(data, filename, COLUMNS, ("display_name", "handle"))
        added, filenames = [], []
        for row in rows:
            added.append(_record(row.get("display_name", ""), row.get("handle", ""), row.get("group"),
                                 row.get("verified", ""), uuid4().hex))
            filenames.append(match_file(row["avatar_file"], avatars.paths) if row.get("avatar_file") else "")
        with TemporaryDirectory() as tmp, ExitStack() as rollback:
            avatars.write(Path(tmp), set(filenames) - {""})
            for rec, name in zip(added, filenames):
                if name:
                    rec["avatar_path"] = self._avatar(Path(tmp) / name, rollback)
            with self._edit_records() as records:
                records.extend(added)
            rollback.pop_all()
        return len(added)


def _record(name, handle, group, badge, key):
    handle = clean_handle(handle)
    if not handle or not name.strip():
        raise InputError("Enter a display name and handle.")
    return dict(id=key, display_name=name.strip(), handle=handle, group=(group or "").strip() or "default",
                verified=verified(badge), avatar_path="")


def _unique(records):
    seen = set()
    for r in records:
        handle = r["handle"].casefold()
        if handle in seen:
            raise InputError("Duplicate handle: {0}", handle)
        seen.add(handle)


def template():
    guide_rows = [
        ("display_name", "Required. Account display name / 必填，账号显示昵称", "Maya Lin"),
        ("handle", "Required & unique. Handle/UID without @ or u/ / 必填且唯一，账号 Handle（无需 @ 或 u/）", "mayalin"),
        ("avatar_file", "Optional. Matching filename in uploaded/Drive avatar pool / 可选，头像池中对应的文件名", "maya.jpg"),
        ("verified", "Optional. Blue verified badge: yes/no, true/false, 1/0 / 可选，是否蓝标认证（默认 no）", "no"),
        ("group", "Optional. Group tag for batch filtering (blank = default) / 可选，分组标签（留空归入 default）", "default"),
    ]
    return workbook("Accounts", COLUMNS, [], guide_rows=guide_rows)


class PoolShortage(InputError):
    def __init__(self, needed, available):
        self.needed = needed
        super().__init__("Select {0} distinct pool accounts for the unassigned roles ({1} available).",
                         needed, available)


def assign(row, accounts, active_ids, rng):
    """Reserve explicit identities first so a pool draw cannot take a later comment's author."""
    slots = [s for s in SLOTS if row.get(s)]
    assigned, reserved, taken = {}, set(), set()

    def reserve(slot, account):
        final = dict(account)
        for field, target in (("name", "display_name"), ("handle", "handle"), ("verified", "verified")):
            v = row.get(f"{slot}_{field}")
            if v not in ("", None):
                if field == "verified":
                    v = verified(v)
                elif field == "handle":
                    v = clean_handle(v)
                final[target] = v
        handle = final["handle"].casefold()
        if not handle:
            raise InputError("Enter a display name and handle.")
        if handle in taken or account["id"] and account["id"] in reserved:
            raise InputError("A post and its comments need distinct accounts: {0}", handle)
        taken.add(handle)
        reserved.add(account["id"])
        assigned[slot] = final

    for slot in slots:
        ref = row.get(slot + "_account")
        handle = clean_handle(row.get(slot + "_handle", ""))
        matches = []
        if ref:
            matches = [r for r in accounts if ref.casefold() in
                       (r["id"].casefold(), r["display_name"].casefold())
                       or clean_handle(ref).casefold() == r["handle"].casefold()]
            if len(matches) != 1:
                raise InputError("Account reference must match one account: {0}", ref)
        elif handle:
            matches = [r for r in accounts if r["handle"].casefold() == handle.casefold()]
        if matches:
            reserve(slot, matches[0])
        elif handle:
            reserve(slot, _record(row.get(slot + "_name") or handle, handle, "", False, ""))
    missing = [s for s in slots if s not in assigned]
    choices = [r for r in accounts if r["id"] in active_ids and r["id"] not in reserved
               and r["handle"].casefold() not in taken]
    if len(choices) < len(missing):
        raise PoolShortage(len(missing), len(choices))
    for slot, account in zip(missing, rng.sample(choices, len(missing))):
        reserve(slot, account)
    return assigned
