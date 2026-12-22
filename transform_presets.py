"""Named transform settings, stored independently of marketing render presets."""
from __future__ import annotations

import json
import uuid

import config
from presets import _write_json
from video_transform import NUMBERS, defaults

BUILTINS = {
    "Light Dedup": {"Zoom": [101., 105.], "Brightness": [-.02, .02], "Speed": [.98, 1.02]},
    "Watermark Crop + Warm": {"Crop_Bottom": [8., 8.], "Filter_Preset": ["warm"]},
    "Strong Remix Variants": {"Zoom": [105., 120.], "Mirror": ["random_h"],
                              "Filter_Preset": ["cool", "film", "vivid"], "Audio_Pitch": [-2., 2.],
                              "Crop_Offset_Mode": ["random"], "Speed": [.9, 1.1]},
}


def records() -> list[dict]:
    builtin = [dict(id=name, name=name, builtin=True, settings={**defaults(), **values},
                    variants=3 if name == "Strong Remix Variants" else 1)
               for name, values in BUILTINS.items()]
    folder = config.PRESETS_ROOT / "video_transform"
    custom = []
    for path in folder.glob("*.json"):
        if path.name.startswith("."):
            continue
        try:
            record = json.loads(path.read_text("utf-8"))
            if record["id"] != path.stem or not isinstance(record["name"], str):
                continue
            settings = {**defaults(), **record["settings"]}
            for key, spec in NUMBERS.items():
                settings[key] = [type(spec.default)(v) for v in settings[key]]
            record["settings"] = settings
            custom.append(record)
        except (OSError, ValueError, TypeError, KeyError):
            continue
    return builtin + sorted(custom, key=lambda r: r["name"].casefold())


def save(name: str, settings: dict, variants: int) -> None:
    name = name.strip()
    if not name:
        raise ValueError("Enter a preset name.")
    if any(r["name"].casefold() == name.casefold() for r in records()):
        raise ValueError("That preset name already exists.")
    key = uuid.uuid4().hex
    _write_json(config.PRESETS_ROOT / "video_transform" / f"{key}.json",
                dict(id=key, name=name, builtin=False, settings=settings, variants=variants))


def delete(key: str) -> None:
    if key in BUILTINS:
        raise ValueError("Built-in presets are read-only.")
    key = uuid.UUID(key).hex
    (config.PRESETS_ROOT / "video_transform" / f"{key}.json").unlink(missing_ok=True)
