"""Persistent named settings for social post batches."""
import json
from uuid import uuid4

import config
from presets import _write_json
from social_post_excel import InputError


def records():
    folder = config.PRESETS_ROOT / "social_post"
    return sorted((json.loads(p.read_text("utf-8")) for p in folder.glob("*.json") if not p.name.startswith(".")),
                  key=lambda p: p["name"].casefold())


def save(name, settings):
    name = name.strip()
    if not name:
        raise InputError("Enter a preset name.")
    if any(r["name"].casefold() == name.casefold() for r in records()):
        raise InputError("That preset name already exists.")
    key = uuid4().hex
    _write_json(config.PRESETS_ROOT / "social_post" / (key + ".json"),
                dict(id=key, name=name, settings=settings))


def delete(key):
    (config.PRESETS_ROOT / "social_post" / (key + ".json")).unlink()
