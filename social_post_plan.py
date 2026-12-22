"""Resolve a worksheet into deterministic, JSON-serializable render items."""
from datetime import date, datetime, timedelta
from decimal import Decimal
from math import isfinite
from pathlib import Path
import random
import re

from integrations.drive import safe_name, unique_names
from social_post_accounts import PoolShortage, assign
from social_post_assets import match_file
from social_post_excel import InputError, SLOTS

RANGES = dict(post_views="80000-120000", post_likes="10000-39000", post_comments="1200-4600",
              post_reposts="500-1500", post_bookmarks="700-3200", comment1_likes="100-1800",
              comment2_likes="50-900", comment1_replies="3-50", comment2_replies="0-30")
PLATFORMS = ("x", "instagram", "reddit", "reddit_highlight")


def defaults():
    return dict(platforms=["x"], distribution="round_robin", theme="dark", orientation="portrait",
                subreddits="plushies, nostalgia, CasualConversation", mode="images", scale=96,
                duration_mode="fixed", seconds=6.0, duration_min=5.0, duration_max=9.0,
                bgm_mode="silent", track="", offset="start", volume=100, fade_in=0.0, fade_out=0.0,
                post_time_mode="fixed", post_time="10:57 AM · Aug 21, 2026", relative_time="4h",
                date_min="2026-08-01", date_max="2026-08-21",
                comment1_time_mode="fixed", comment2_time_mode="fixed",
                comment1_time="7m", comment2_time="2h", comment1_minutes_min=5, comment1_minutes_max=60,
                comment2_minutes_min=10, comment2_minutes_max=120, seed="", delivery="local",
                drive_folder="", chunk_size=100, email="", **RANGES)


def metric_range(text):
    def number(token):
        match = re.fullmatch(r"(\d+(?:\.\d+)?)\s*([kmb]?)", token.strip().lower().replace(",", ""))
        if not match:
            raise InputError("Invalid engagement count: {0}", text)
        value = Decimal(match[1]) * {"": 1, "k": 1000, "m": 10**6, "b": 10**9}[match[2]]
        if value != value.to_integral_value():
            raise InputError("Invalid engagement count: {0}", text)
        return int(value)
    parts = re.split(r"\s*[-–]\s*", str(text), maxsplit=1)
    low, high = number(parts[0]), number(parts[-1])
    if low > high:
        raise InputError("Range minimum exceeds maximum: {0}", text)
    return low, high


def sample_metrics(row, options, rng):
    bounds = {k: metric_range(row.get(k) or options[k]) for k in RANGES
              if not k.startswith("comment") or row.get(k.split("_")[0])}
    ranged = {key for key, (lo, hi) in bounds.items() if lo < hi}
    children = {"post_views": ["post_likes"], "post_likes": [k for k in bounds if k == "post_comments"
                                                             or k.startswith("comment") and k.endswith("likes")]}
    # Propagate the minimum needed downstream before drawing a parent count.
    for parent in ("post_likes", "post_views"):
        lo, hi = bounds[parent]
        if lo < hi:
            bounds[parent] = max(lo, *(bounds[k][0] for k in children[parent])), hi
    values = {}
    for key, (lo, hi) in bounds.items():
        for parent, keys in children.items():
            if key in keys and key in ranged:
                hi = min(hi, values[parent])
        if lo > hi:
            raise InputError("Engagement ranges cannot satisfy the ordering for {0}.", key)
        values[key] = rng.randint(lo, hi)
    return values


def relative(minutes):
    if minutes < 60:
        return f"{minutes}m"
    if minutes < 1440:
        return f"{minutes // 60}h"
    return f"{minutes // 1440}d"


def _date_sample(start, end, platform, rng):
    try:
        first, last = date.fromisoformat(start), date.fromisoformat(end)
    except ValueError:
        raise InputError("Invalid date range: {0}", f"{start} – {end}") from None
    minutes = ((last - first).days + 1) * 1440
    if minutes <= 0:
        raise InputError("Choose an end date on or after the start date.")
    index = rng.randrange(minutes)
    stamp = datetime.combine(first, datetime.min.time()) + timedelta(minutes=index)
    return stamp.strftime("%I:%M %p · %b %d, %Y").lstrip("0") if platform == "x" else relative(minutes - index)


def _time_override(value, platform, rng):
    dates = re.fullmatch(r"(\d{4}-\d{2}-\d{2})\s*(?:\.\.|[-–])\s*(\d{4}-\d{2}-\d{2})", value)
    if dates:
        return _date_sample(*dates.groups(), platform, rng)
    ages = re.fullmatch(r"(\d+)\s*([mhd]?)\s*(?:\.\.|[-–])\s*(\d+)\s*([mhd])", value, re.I)
    if ages:
        units = {"m": 1, "h": 60, "d": 1440}
        low = int(ages[1]) * units[(ages[2] or ages[4]).lower()]
        high = int(ages[3]) * units[ages[4].lower()]
        if low > high:
            raise InputError("Range minimum exceeds maximum: {0}", value)
        return relative(rng.randint(low, high))
    return value


def _times(row, o, platform, rng):
    times = {}
    for slot in SLOTS:
        if not row.get(slot):
            continue
        key = slot + "_time"
        if row.get(key):
            times[key] = _time_override(row[key], platform, rng)
        elif o[key + "_mode"] == "fixed":
            times[key] = o["relative_time"] if slot == "post" and platform != "x" else o[key]
        elif slot == "post":
            times[key] = _date_sample(o["date_min"], o["date_max"], platform, rng)
        else:
            low, high = o[slot + "_minutes_min"], o[slot + "_minutes_max"]
            if low > high:
                raise InputError("Range minimum exceeds maximum: {0}", key)
            times[key] = relative(rng.randint(low, high))
    return times


def plan(rows, options, accounts, active_ids, pools, seed, *, errors=None):
    items, names, issues = [], [], []
    active_ids = set(active_ids)
    for index, row in enumerate(rows):
        try:
            rng = random.Random(f"{seed}/{row['_row']}")
            meta = _resolve(row, options, index, accounts, active_ids, pools, rng)
        except InputError as exc:
            issues.append(RowError(row["_row"], exc))
            continue
        base = safe_name(row.get("output_name") or f"post_{row['_row']:04d}")
        if Path(base).suffix.lower() in (".mp4", ".png"):
            base = Path(base).stem
        names.append(base + ".png")
        items.append(dict(idx=row["_row"], meta=meta))
    if issues:
        issues.sort(key=lambda issue: issue.detail.needed if isinstance(issue.detail, PoolShortage) else 0,
                    reverse=True)
        if errors is None:
            raise issues[0]
        errors.extend(issues)
    for item, name in zip(items, unique_names(names)):
        stem = Path(name).stem
        item["name"] = stem
        item["meta"]["png"] = stem + ".png" if options["mode"] != "videos" else ""
        item["meta"]["mp4"] = stem + ".mp4" if options["mode"] != "images" else ""
    return items


class RowError(InputError):
    def __init__(self, row, error):
        self.row = row
        self.detail = error
        super().__init__("Row {0}: {1}", row, str(error))


def _resolve(row, o, index, accounts, active_ids, pools, rng):
    platform = row.get("platform")
    if not platform:
        if not o["platforms"]:
            raise InputError("Select at least one platform.")
        platform = (rng.choice(o["platforms"]) if o["distribution"] == "random"
                    else o["platforms"][index % len(o["platforms"])])
    platform_key = re.sub(r"[\s_-]+", "_", platform.strip().lower())
    platform = {"twitter": "x", "ig": "instagram", "x_(twitter)": "x",
                "reddit2": "reddit_highlight", "reddit_qa": "reddit_highlight"}.get(platform_key, platform_key)
    theme = (row.get("theme") or o["theme"]).lower()
    orient = (row.get("orientation") or o["orientation"]).lower()
    orient = {"9:16": "portrait", "16:9": "landscape"}.get(orient, orient)
    for key, value, choices in (("platform", platform, PLATFORMS), ("theme", theme, ("dark", "light")),
                                ("orientation", orient, ("portrait", "landscape"))):
        if value not in choices:
            raise InputError("Invalid {0}: {1}", key, value)
    people = assign(row, accounts, active_ids, rng)
    for slot, person in people.items():
        avatar = row.get(slot + "_avatar")
        if avatar:
            person["avatar"] = "avatars/" + match_file(avatar, pools["avatars"])
        else:
            path = person["avatar_path"]
            person["avatar"] = "pool/" + Path(path).name if path else ""
    image = ""
    if platform == "instagram":
        if row.get("post_image"):
            image = match_file(row["post_image"], pools["images"])
        elif pools["images"]:
            image = rng.choice(pools["images"])
    subs = [s.strip().removeprefix("r/") for s in (row.get("subreddit") or o["subreddits"]).split(",") if s.strip()]
    if platform in ("reddit", "reddit_highlight") and not subs:
        raise InputError("Enter a subreddit or subreddit pool.")
    meta = dict(platform=platform, theme=theme, orientation=orient, subreddit=rng.choice(subs) if subs else "",
                accounts=people, post_image=image, post_title=row.get("post_title", ""),
                metrics=sample_metrics(row, o, rng), times=_times(row, o, platform, rng),
                publish_title=row.get("publish_title", ""), publish_tags=row.get("publish_tags", ""),
                bgm_file="", duration=None, **{s: row[s] for s in SLOTS if row.get(s)})
    if o["mode"] != "images":
        meta.update(_video_options(row, o, pools["music"], rng))
    return meta


def _video_options(row, o, music, rng):
    track = row.get("bgm_file") or (o["track"] if o["bgm_mode"] == "fixed" else "")
    if track:
        bgm_file = match_file(track, music)
    elif o["bgm_mode"] == "random" and music:
        bgm_file = rng.choice(music)
    elif o["bgm_mode"] != "silent":
        raise InputError("Select a BGM track or choose silent audio.")
    else:
        bgm_file = ""
    seconds = o["seconds"]
    if row.get("duration"):
        try:
            seconds = float(row["duration"])
        except ValueError:
            raise InputError("Invalid duration: {0}", row["duration"]) from None
    elif o["duration_mode"] == "range":
        if o["duration_min"] > o["duration_max"]:
            raise InputError("Range minimum exceeds maximum: {0}", "duration")
        seconds = rng.uniform(o["duration_min"], o["duration_max"])
    if not isfinite(seconds) or seconds <= 0:
        raise InputError("Invalid duration: {0}", seconds)
    match = not row.get("duration") and o["duration_mode"] == "match_bgm"
    return dict(bgm_file=bgm_file, duration=seconds, match_bgm=match,
                offset_fraction=rng.random() if o["offset"] == "random" else 0)
