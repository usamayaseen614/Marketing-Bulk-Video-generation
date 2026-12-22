"""Exercise the same planner, browser, encoders, queue and UI used in production."""
import csv
from array import array
from datetime import time
from io import BytesIO, StringIO
import json
from pathlib import Path
import random
import subprocess
from threading import Barrier
from zipfile import ZipFile

from openpyxl import Workbook, load_workbook
from PIL import Image
from playwright.sync_api import sync_playwright
import pytest

import config
from integrations import drive
from jobs import store, worker
from jobs.runners import social_post as runner
from social_post_accounts import AccountPool, assign, template as account_template
from social_post_assets import SocialAssets, IMAGES, MUSIC
import social_post_excel as excel
import social_post_plan as plan
import social_post_presets as presets
import social_post_renderer as renderer

ROOT = Path(__file__).resolve().parents[1]


def upload(name, data):
    file = BytesIO(data)
    file.name = name
    return file


def png_bytes(color="orange"):
    out = BytesIO()
    Image.new("RGB", (80, 60), color).save(out, "PNG")
    return out.getvalue()


def sheet(rows):
    book = Workbook()
    for row in rows:
        book.active.append(row)
    buf = BytesIO()
    book.save(buf)
    return buf.getvalue()


def pools():
    return {group: SocialAssets() for group in ("avatars", "music", "images")}


def planned(rows, options=None, assets=None):
    assets = assets or pools()
    return plan.plan(rows, options or plan.defaults(), [], [], {k: v.paths for k, v in assets.items()}, 192)


@pytest.fixture
def db(tmp_path, monkeypatch):
    jobs = tmp_path / "jobs"
    jobs.mkdir()
    monkeypatch.setattr(config, "JOBS_ROOT", jobs)
    monkeypatch.setattr(config, "DB_PATH", jobs / "test.db")
    monkeypatch.setattr(config, "PRESETS_ROOT", jobs / "_presets")
    store.init_db()
    return jobs


def test_three_column_batch():
    data = [["post", "comment 1", "comment 2"], *[[f"Post {i}", "First", "Second"] for i in range(100)]]
    rows = excel.read_sheet(sheet(data))
    assert [r["_row"] for r in rows] == list(range(2, 102))
    assert [r["post"] for r in rows] == [line[0] for line in data[1:]]
    assert all(r["comment1"] == "First" and r["comment2"] == "Second" for r in rows)


def test_sheet_and_template():
    data = sheet([[" POST ", "comment_1", "Comment 2"], ["A\nB", None, "second"],
                  [None, "orphan comment"], ["C", "first"]])
    assert excel.read_sheet(data) == [dict(post="A\nB", comment2="second", _row=2),
                                      dict(post="C", comment1="first", _row=4)]
    full = excel.template()
    book = load_workbook(BytesIO(full), read_only=True)
    try:
        assert book.sheetnames == ["Posts", "Guide"]
        post_rows = list(book["Posts"].values)
        assert post_rows == [excel.COLUMNS]
        guide_rows = list(book["Guide"].values)
        assert guide_rows[0] == ("Column / 列", "Description & Values / 说明与取值", "Example / 示例")
        guide_cols = {r[0] for r in guide_rows[1:]}
        assert set(excel.COLUMNS).issubset(guide_cols)
        assert all(r[1] and r[2] for r in guide_rows[1:])
    finally:
        book.close()
    assert excel.read_sheet(full) == []
    row = excel.read_sheet(sheet([["post", "post views", "comment1_time"], ["text", 1200.0, time(10, 57)]]))[0]
    assert row["post_views"] == "1200" and row["comment1_time"] == "10:57 AM"
    ratio = sheet([["post", "post_handle", "orientation", "duration"],
                   ["P", "author", time(16, 9), time(0, 0, 6, 500000)]])
    video = planned(excel.read_sheet(ratio), dict(plan.defaults(), mode="videos"))[0]["meta"]
    assert video["orientation"] == "landscape" and video["duration"] == 6.5
    with pytest.raises(ValueError, match="Missing column"):
        excel.read_sheet(b"comment1\nX", "a.csv")
    with pytest.raises(ValueError, match="same header"):
        excel.read_sheet(b"post,comment 1,Comment_1\nX,a,b", "a.csv")


def test_highlight_worksheet_guide():
    book = load_workbook(BytesIO(excel.template()))
    try:
        header = {cell.value: cell for cell in book["Posts"][1]}
        assert len(header) == 41
        guide = {name: desc for name, desc, _ in book["Guide"].values}
        for column in ("platform", "subreddit", "post_title"):
            assert "reddit_highlight" in header[column].comment.text and "reddit_highlight" in guide[column]
        assert all(alias in guide["platform"] for alias in ("reddit2", "reddit_qa"))
    finally:
        book.close()


@pytest.mark.parametrize("alias", ["reddit_highlight", "Reddit-Highlight", "REDDIT HIGHLIGHT",
                                   "reddit2", "Reddit_QA", "reddit-qa", " reddit  QA "])
def test_highlight_excel_alias(alias):
    rows = excel.read_sheet(sheet([["post", "post_handle", "platform", "subreddit"],
                                   ["A question?", "asker", alias, "r/AskReddit"]]))
    m = planned(rows)[0]["meta"]
    assert (m["platform"], m["subreddit"], m["times"]["post_time"]) == ("reddit_highlight", "AskReddit", "4h")


def test_highlight_page_setting_and_subreddit_pool():
    options = dict(plan.defaults(), platforms=["reddit_highlight"], subreddits="", post_time_mode="range")
    row = dict(excel.SAMPLE, _row=2)
    with pytest.raises(plan.RowError, match="Enter a subreddit"):
        planned([row], options)
    row["subreddit"] = "AskReddit"
    highlight = planned([row], options)[0]["meta"]
    classic = planned([dict(row, platform="reddit")], options)[0]["meta"]
    assert highlight["platform"] == "reddit_highlight"
    assert highlight["times"] == classic["times"]


def test_accounts_import_and_snapshot(db):
    p = AccountPool()
    a = p.save("Author", "@AUTHOR", "team", True, avatar=BytesIO(png_bytes()))
    assert p.root == db.parent / "social_accounts"
    assert AccountPool().records("team") == [a]
    p.save("Editor", "AUTHOR", "other", False, a["id"])
    assert AccountPool().records("other")[0]["avatar_path"] == a["avatar_path"]
    images = SocialAssets.files([upload("avatar.png", png_bytes("red"))])
    assert p.import_table(b"display_name,handle,avatar_file,verified,group\nOne,one,avatar.png,yes,team",
                          "pool.csv", images) == 1
    acct_tpl = account_template()
    acct_book = load_workbook(BytesIO(acct_tpl), read_only=True)
    try:
        assert acct_book.sheetnames == ["Accounts", "Guide"]
        assert list(acct_book["Accounts"].values) == [("display_name", "handle", "avatar_file", "verified", "group")]
        acct_guide = list(acct_book["Guide"].values)
        assert acct_guide[0] == ("Column / 列", "Description & Values / 说明与取值", "Example / 示例")
        assert {r[0] for r in acct_guide[1:]} == {"display_name", "handle", "avatar_file", "verified", "group"}
    finally:
        acct_book.close()
    assert p.import_table(acct_tpl, "pool.xlsx", images) == 0
    populated_accounts = sheet([["display_name", "handle", "avatar_file", "verified", "group"],
                                ["Post Author", "post_author", "", "no", "default"]])
    assert p.import_table(populated_accounts, "pool.xlsx", images) == 1
    with pytest.raises(ValueError, match="Duplicate handle"):
        p.import_table(populated_accounts, "pool.xlsx", images)
    people = p.records()
    assert len(people) == 3 and p.records("team")[0]["verified"]
    options, assets = plan.defaults(), pools()
    row = dict(post="Content", post_account="editor", _row=2)
    items = plan.plan([row], options, people, [], {k: v.paths for k, v in assets.items()}, 17)
    jid = runner.enqueue(items, assets, options, "snapshot")
    p.delete(a["id"])
    person = items[0]["meta"]["accounts"]["post"]
    assert (store.assets_dir(jid) / person["avatar"]).is_file()
    assert not Path(a["avatar_path"]).exists() and len(p.records()) == 2


def test_account_import_preserves_edits_during_drive_download(db, monkeypatch):
    pool = AccountPool()
    images = SocialAssets(remote={"avatar.png": {"id": "remote", "size": 0}})

    def download(file_id, path, size):
        pool.save("Saved during download", "another")
        path.write_bytes(png_bytes())

    monkeypatch.setattr(drive, "download_file", download)
    pool.import_table(b"display_name,handle,avatar_file\nNew,new,avatar.png", "accounts.csv", images)
    assert {r["handle"] for r in pool.records()} == {"another", "new"}
    avatars = set((pool.root / "avatars").iterdir())
    with pytest.raises(excel.InputError, match="Duplicate handle"):
        pool.save("Duplicate", "new", avatar=BytesIO(png_bytes()))
    assert set((pool.root / "avatars").iterdir()) == avatars


def test_explicit_roles_and_collision(db):
    p = AccountPool()
    people = [p.save(x, "h" + x) for x in ("a", "b", "c")]
    ids = [r["id"] for r in people]
    row = dict(post="p", comment1="1", comment2="2", _row=4)
    for seed in range(12):
        assigned = assign(dict(row, comment2_account="HA", comment2_name="Custom"),
                          people, ids, random.Random(seed))
        assert len({r["id"] for r in assigned.values()}) == 3
        assert assigned["comment2"]["display_name"] == "Custom"
    with pytest.raises(ValueError, match="3 distinct.*2 available"):
        assign(row, people, ids[:2], random.Random(1))
    with pytest.raises(ValueError, match="distinct accounts"):
        assign(dict(row, post_account=ids[0], comment1_handle="@ha"), people, ids, random.Random(1))
    a = assign(dict(row, comment2="", post_account="B", comment1_handle="u/reader", comment1_verified="yes"),
               people, [], random.Random(1))
    assert set(a) == {"post", "comment1"} and a["comment1"]["verified"] and a["comment1"]["handle"] == "reader"


def test_assets_zip_and_drive(tmp_path, monkeypatch):
    buf = BytesIO()
    with ZipFile(buf, "w") as z:
        for name in ["a/ONE.MP4", "two.m4a", "a/bg.jpg", "../danger.wav", "__MACOSX/x.wav"]:
            z.writestr(name, b"test")
    music = SocialAssets.zip(buf, MUSIC)
    assert music.paths == ["a/ONE.MP4", "two.m4a"]
    assert SocialAssets.zip(buf, IMAGES).paths == ["a/bg.jpg"]
    music.write(tmp_path, music.paths)
    assert (tmp_path / "a/ONE.MP4").read_bytes() == b"test"
    entries = [dict(id=n, name=n, mimeType="application/octet-stream", size="4") for n in ("one.mp4", "two.aac")]
    monkeypatch.setattr(drive, "folder_info", lambda identity: {"id": identity})
    monkeypatch.setattr(drive, "_children", lambda _: entries)
    assert SocialAssets.folder("source", "soundtrack").paths == ["one.mp4", "two.aac"]


def test_metrics_time_and_distribution():
    assert [renderer.shorthand(n) for n in (342, 4600, 38900, 1200000)] == ["342", "4.6K", "38.9K", "1.2M"]
    assert plan.metric_range("38.9K–1.2M") == (38900, 1200000)
    with pytest.raises(ValueError):
        plan.metric_range("20-10")
    row = dict(excel.SAMPLE, _row=2, post_likes="1K-50K", post_views="1K-55K", comment2_likes="48K")
    o = dict(plan.defaults(), platforms=["reddit", "instagram"], post_time_mode="range",
             comment2_time_mode="range", comment2_minutes_min=120, comment2_minutes_max=120)
    rows = [row, dict(row, _row=4), dict(row, _row=5, platform="Twitter", theme="light", orientation="16:9")]
    items = planned(rows, o)
    assert items == planned(rows, o)
    assert [i["meta"]["platform"] for i in items] == ["reddit", "instagram", "x"]
    assert items[-1]["meta"]["orientation"] == "landscape" and items[-1]["meta"]["theme"] == "light"
    assert "2026" in items[-1]["meta"]["times"]["post_time"] and items[-1]["meta"]["times"]["comment2_time"] == "2h"
    for i in items:
        m = i["meta"]["metrics"]
        assert m["post_views"] >= m["post_likes"] >= m["post_comments"]
        assert m["post_likes"] >= m["comment2_likes"] == 48000


@pytest.mark.parametrize("field,group", [("post_avatar", "avatars"), ("post_image", "images"), ("bgm_file", "music")])
def test_worksheet_assets_stay_in_pool(tmp_path, field, group):
    assets = pools()
    name = "asset.wav" if group == "music" else "asset.png"
    assets[group] = SocialAssets.files([upload("../" + name, b"asset")])
    assert assets[group].paths == [name]
    assets[group].write(tmp_path / group, [name])
    assert (tmp_path / group / name).read_bytes() == b"asset"
    row = dict(excel.SAMPLE, _row=2, platform="instagram", **{field: "../" + name})
    with pytest.raises(plan.RowError, match="matching asset"):
        planned([row], dict(plan.defaults(), mode="both"), assets)


def test_override_errors_and_unique_names():
    row = dict(excel.SAMPLE, _row=2, output_name="clip")
    names = [i["meta"]["png"] for i in planned([row, dict(row, _row=3, output_name="CLIP.png")])]
    assert names == ["clip.png", "CLIP_2.png"]
    for raw in (dict(platform="youtube"), dict(theme="green"), dict(orientation="wrong"),
                dict(comment1_account="missing"), dict(post_likes="bad")):
        with pytest.raises(plan.RowError, match="Row 2"):
            planned([dict(row, **raw)])
    # Images-only sheets do not need to resolve soundtrack names or duration.
    assert planned([dict(row, duration="bad", bgm_file="absent")])[0]["meta"]["duration"] is None


@pytest.fixture
def capture():
    with renderer.screenshots() as screenshot:
        yield screenshot


@pytest.mark.parametrize("platform,photo,title", [("x", False, ""), ("instagram", False, ""),
                         ("instagram", True, ""), ("reddit", False, ""), ("reddit", False, "Title"),
                         ("reddit_highlight", False, ""), ("reddit_highlight", False, "Title")])
@pytest.mark.parametrize("theme", ["dark", "light"])
def test_dynamic_fragment(capture, tmp_path, platform, photo, title, theme):
    assets = pools()
    if photo:
        assets["images"] = SocialAssets.files([upload("photo.png", png_bytes())])
        assets["images"].write(tmp_path / "images", ["photo.png"])
    heights = []
    for n in range(3):
        row = dict(excel.SAMPLE, _row=2, platform=platform, theme=theme, post_title=title,
                   post="First line\nSecond line <article> 🧸")
        if n < 2:
            row.pop("comment1")
        if n < 1:
            row.pop("comment2")
        m = planned([row], assets=assets)[0]["meta"]
        assert len(m["accounts"]) == 1 + n
        capture(m, tmp_path, tmp_path / "fragment.png")
        with Image.open(tmp_path / "fragment.png") as im:
            assert im.width == 1080
            dark_bg = (14, 17, 19) if platform in ("reddit", "reddit_highlight") else (0, 0, 0)
            assert im.getpixel((0, 0))[:3] == ((255, 255, 255) if theme == "light" else dark_bg)
            assert im.getpixel((0, im.height - 1)) == im.getpixel((0, 0))
            if platform == "reddit_highlight":
                card_rgb = (254, 248, 214) if theme == "light" else (36, 31, 14)
                footer = im.getpixel((im.width // 2, im.height - 36))[:3]
                assert footer == (card_rgb if n else im.getpixel((0, 0))[:3])
            heights.append(im.height)
    assert heights[0] < heights[1] < heights[2]


def test_mobile_post_controls(tmp_path):
    assets = pools()
    assets["images"] = SocialAssets.files([upload("photo.png", png_bytes())])
    assets["images"].write(tmp_path / "images", ["photo.png"])
    with sync_playwright() as pw:
        browser = pw.chromium.launch(args=["--no-sandbox", "--disable-dev-shm-usage"])
        page = browser.new_page(viewport={"width": 360, "height": 800})
        for platform in ("x", "instagram", "reddit"):
            row = dict(excel.SAMPLE, _row=2, platform=platform, theme="light", post="Photo by @a_friend")
            meta = planned([row], assets=assets)[0]["meta"]
            page.set_content(f'<style>{renderer.CSS}</style><body class="{platform} light">'
                             f'<main>{renderer._fragment(meta, tmp_path)}</main></body>')
            assert page.locator("header [aria-label=More]").is_visible()
            if platform == "x":
                icons = page.locator("main > .actions svg")
                assert [i.get_attribute("aria-label") for i in icons.all()] == [
                    "reply", "repost", "heart", "bookmark", "share"]
                icons = page.locator(".comment").first.locator(".actions svg")
                assert [i.get_attribute("aria-label") for i in icons.all()] == [
                    "reply", "repost", "heart", "views", "bookmark", "share"]
                assert page.locator(".stamp").evaluate("el => getComputedStyle(el).borderBottomWidth") == "0px"
                assert page.locator("main > .actions + .reply-sort").evaluate(
                    "el => [el.offsetWidth, getComputedStyle(el).borderTopWidth]") == [360, "1px"]
            elif platform == "instagram":
                assert page.get_by_text("post_author", exact=True).count() == 2
                assert page.get_by_text("first_reader", exact=True).is_visible()
                assert page.get_by_text("Photo by @a_friend", exact=False).is_visible()
                comment = page.locator(".comment").last
                assert comment.evaluate("el => getComputedStyle(el).borderTopWidth") == "0px"
                assert comment.locator(".ig-like").inner_text() == renderer.shorthand(meta["metrics"]["comment2_likes"])
            else:
                assert page.get_by_text("r/" + meta["subreddit"], exact=True).is_visible()
                assert page.locator("header .follow").inner_text() == "Join"
                assert page.locator("main > .comment").count() == 2
                assert page.locator("h2, .highlight-card, .conversation").count() == 0
                assert page.locator("main > .post-text").inner_text() == row["post"]
                assert page.locator(".comment .actions [aria-label=More]").count() == 2
                assert page.locator(".pill").last.inner_text() == "Share"
        browser.close()


def test_highlight_post_and_thread_layout(tmp_path):
    assets = pools()
    assets["avatars"] = SocialAssets.files([upload("reader.png", png_bytes())])
    assets["avatars"].write(tmp_path / "avatars", ["reader.png"])
    row = dict(excel.SAMPLE, _row=2, platform="reddit_highlight", subreddit="AskReddit",
               post="A question?", post_title="  ", comment1="First line.\n\nAnother paragraph.",
               comment2_avatar="reader.png")
    with sync_playwright() as pw:
        browser = pw.chromium.launch(args=["--no-sandbox", "--disable-dev-shm-usage"])
        page = browser.new_page(viewport={"width": 360, "height": 800})
        for slots in [(), ("comment1",), ("comment2",), ("comment1", "comment2")]:
            inputs = {k: v for k, v in row.items() if k not in ("comment1", "comment2") or k in slots}
            if len(slots) == 2:
                inputs["post_title"] = "A headline"
            m = planned([inputs], assets=assets)[0]["meta"]
            page.set_content(f'<style>{renderer.CSS}</style><body class="reddit_highlight light">'
                             f'<main>{renderer._fragment(m, tmp_path)}</main></body>')
            assert page.locator("h2").inner_text() == ("A headline" if len(slots) == 2 else row["post"])
            assert page.locator(".post-text").all_inner_texts() == ([row["post"]] if len(slots) == 2 else [])
            assert page.locator("header .by b").inner_text() == "r/AskReddit"
            assert page.locator("header .who").inner_text() == "u/post_author"
            assert page.locator("header [aria-label=More]").is_visible()
            assert page.get_by_text("Join", exact=True).count() == 0
            assert page.locator(".pill").all_inner_texts() == [
                renderer.shorthand(m["metrics"]["post_likes"]), renderer.shorthand(m["metrics"]["post_comments"]),
                "", "Share"]
            assert page.locator(".pill [aria-label=award]").is_visible()
            assert page.get_by_text("Join the conversation", exact=True).is_visible()
            assert page.get_by_text("Best", exact=True).is_visible()
            assert page.get_by_text("Search Comments", exact=True).is_visible()
            card = page.locator(".highlight-card")
            assert card.count() == int(bool(slots))
            assert card.locator(":scope > .highlight-reply").count() == int(bool(slots))
            replies = card.locator(".reply-core")
            assert replies.count() == len(slots)
            for index, slot in enumerate(slots):
                reply = replies.nth(index)
                assert reply.locator(".by b").inner_text() == row[slot + "_handle"]
                assert reply.locator(".when").inner_text() == "• " + m["times"][slot + "_time"]
                assert reply.locator(".text").inner_text() == row[slot]
                assert reply.locator(".count").all_inner_texts() == [renderer.shorthand(m["metrics"][slot + "_likes"]), "Reply"]
                assert reply.locator("img.avatar").count() == int(slot == "comment2")
            child_avatar = card.locator(".highlight-reply > .highlight-reply .avatar")
            assert child_avatar.count() == int(len(slots) == 2)
            if len(slots) == 2:
                child = child_avatar.bounding_box()
                assert child["x"] == replies.first.locator(".text").bounding_box()["x"]
                bar = replies.first.locator(".actions").bounding_box()
                assert child["y"] >= bar["y"] + bar["height"]
        browser.close()


@pytest.mark.parametrize("platform", plan.PLATFORMS)
def test_html_escapes_worksheet_text(tmp_path, platform):
    text = '<em data-label="a&b">literal</em>'
    row = dict(excel.SAMPLE, _row=2, platform=platform, post=text, post_name=text, comment1=text,
               comment1_handle=text, post_time=text, post_title=text, subreddit=text)
    fragment = renderer._fragment(planned([row])[0]["meta"], tmp_path)
    assert text not in fragment and "<em " not in fragment
    assert "&lt;em data-label=&quot;a&amp;b&quot;&gt;literal&lt;/em&gt;" in fragment


@pytest.mark.parametrize("orientation,ext,mode,seconds", [("portrait", "wav", "fixed", 1.25),
                                                        ("landscape", "mp4", "match_bgm", 0.6)])
def test_real_video(tmp_path, orientation, ext, mode, seconds):
    track = tmp_path / f"music.{ext}"
    args = ["ffmpeg", "-loglevel", "error", "-y"]
    if ext == "mp4":
        args += ["-f", "lavfi", "-i", "color=c=red:s=32x32"]
    subprocess.run([*args, "-f", "lavfi", "-i", "sine=frequency=500", "-t", "0.6", str(track)], check=True)
    assets = pools()
    assets["music"] = SocialAssets.files([upload(track.name, track.read_bytes())])
    o = dict(plan.defaults(), mode="videos", duration_mode=mode, seconds=seconds, offset="random",
             fade_in=.1, fade_out=.1, volume=75, bgm_mode="fixed", track=track.name)
    m = planned([dict(excel.SAMPLE, _row=2)], o, assets)[0]["meta"]
    png = tmp_path / "post.png"
    Image.new("RGB", (1080, 1251), "white").save(png)
    frame = renderer.video_frame(png, orientation, 96)
    size = (1080, 1920) if orientation == "portrait" else (1920, 1080)
    assert frame.size == size
    border = [(size[0] // 2, 0), (0, size[1] // 2), (size[0] // 2, size[1] - 1), (size[0] - 1, size[1] // 2)]
    assert all(frame.getpixel(point) == (0, 0, 0) for point in border)
    frame.save(tmp_path / "frame.png")
    dest = tmp_path / "test.mp4"
    assert renderer.encode(tmp_path / "frame.png", dest, m, o, track) == pytest.approx(seconds, abs=.04)
    result = subprocess.check_output(["ffprobe", "-v", "error", "-show_streams", "-show_format", "-of", "json", dest])
    info = json.loads(result)
    v, a = info["streams"]
    assert (v["width"], v["height"]) == size and v["codec_name"] == "h264" and a["codec_name"] == "aac"
    assert float(a["duration"]) == pytest.approx(seconds, abs=.04)
    assert float(info["format"]["duration"]) == pytest.approx(seconds, abs=.05)
    buf = subprocess.check_output(["ffmpeg", "-loglevel", "error", "-i", dest, "-frames:v", "1", "-f", "image2pipe",
                                   "-vcodec", "png", "-"])
    with Image.open(BytesIO(buf)) as decoded:
        assert all(decoded.getpixel(point) == (0, 0, 0) for point in border)
        assert min(decoded.getpixel((size[0] // 2, size[1] // 2))) >= 250


@pytest.mark.parametrize("mode,exts,workers", [
    ("images", {"png"}, 1), ("videos", {"mp4"}, 2), ("both", {"png", "mp4"}, 2),
])
def test_queue_and_resume(db, mode, exts, workers, monkeypatch):
    from unittest.mock import patch

    monkeypatch.setattr(config, "SOCIAL_POST_IMAGE_WORKERS", 1)
    monkeypatch.setattr(config, "SOCIAL_POST_WORKERS", 2)
    encoding = Barrier(2, timeout=15)
    workspaces = set()

    def encode(frame, destination, *args):
        workspaces.add(frame.parent)
        encoding.wait()
        return renderer.encode(frame, destination, *args)

    monkeypatch.setattr(runner, "encode", encode)
    o = dict(plan.defaults(), mode=mode, seconds=.2)
    rows = [dict(excel.SAMPLE, _row=n, output_name=f"bear_{n}", publish_tags="#bear", publish_title="Bear") for n in (2, 5)]
    rows[1]["platform"] = "reddit_qa"
    jid = runner.enqueue(planned(rows, o), pools(), o, "queue")
    job = store.claim_next_job()
    assert worker._get_runner(job["kind"]) == runner.run
    with patch.object(runner, "screenshots", wraps=renderer.screenshots) as sessions:
        result = runner.run(job)
    assert sessions.call_count == workers
    assert result["rendered"] == 2 and not result.get("error")
    paths = list(store.videos_dir(jid).iterdir())
    original = {p: p.stat().st_mtime_ns for p in paths}
    if "mp4" in exts:
        assert len(workspaces) == 2 and not any(path.exists() for path in workspaces)
        streams = subprocess.check_output(["ffprobe", "-v", "error", "-show_entries", "stream=codec_name",
                                           "-of", "csv=p=0", store.videos_dir(jid) / "bear_2.mp4"], text=True)
        assert streams.splitlines() == ["h264"]
    with ZipFile(result["zip_path"]) as z:
        assert set(z.namelist()) == {"manifest.csv", *(f"bear_{n}.{ext}" for n in (2, 5) for ext in exts)}
        records = list(csv.DictReader(StringIO(z.read("manifest.csv").decode("utf-8-sig"))))
    assert [r["row_index"] for r in records] == ["2", "5"]
    assert [r["platform"] for r in records] == ["x", "reddit_highlight"]
    for r in records:
        assert r["status"] == store.ITEM_DONE and r["post_account"] == "post_author"
        assert r["publish_tags"] == "#bear" and r["publish_title"] == "Bear"
        assert bool(r["png"]) == ("png" in exts) and bool(r["mp4"]) == ("mp4" in exts)
    # Resume with the second item's checkpoint still pending.
    store.update_item(jid, 5, render_status=store.ITEM_PENDING)
    assert runner.run(job)["rendered"] == 2
    for path in paths:
        assert path.stat().st_mtime_ns == original[path]


@pytest.mark.parametrize("ext,duration", [("mp4", None), ("mp4", 1.2), ("mkv", None)])
def test_video_soundtrack_with_delayed_audio(tmp_path, ext, duration):
    track = tmp_path / f"delayed.{ext}"
    output_args = ["-live", "1", "-c:a", "pcm_s16le"] if ext == "mkv" else []
    subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "color=s=32x32:d=2",
                    "-itsoffset", "1", "-f", "lavfi", "-i", "sine=duration=0.3", *output_args, track], check=True)
    frame, output = tmp_path / "frame.png", tmp_path / "output.mp4"
    Image.new("RGB", (64, 64)).save(frame)
    meta = dict(duration=duration, match_bgm=duration is None, offset_fraction=0)
    actual = renderer.encode(frame, output, meta, dict(plan.defaults(), fade_out=5.0), track)
    assert actual == pytest.approx(duration or 0.3, abs=.04)
    pcm = subprocess.check_output(["ffmpeg", "-v", "error", "-i", output, "-map", "0:a:0",
                                   "-ar", "8000", "-ac", "1", "-f", "s16le", "-"])
    samples = array("h", pcm)
    assert len(samples) / 8000 == pytest.approx(actual, abs=.04)
    assert max(map(abs, samples[:800])) > 500
    assert max(map(abs, samples[-400:])) < max(map(abs, samples[:400])) / 2
    if duration:
        assert max(map(abs, samples[4800:5600])) > 500


def test_cancellation_and_presets(db):
    o = dict(plan.defaults(), mode="both", volume=70)
    presets.save("Launch", o)
    record = presets.records()[0]
    assert record["settings"] == o
    presets.delete(record["id"])
    assert not presets.records()
    jid = runner.enqueue(planned([dict(excel.SAMPLE, _row=2)], o), pools(), o, "cancel")
    assert store.cancel_job(jid)
    assert store.assets_dir(jid).is_dir() and store.resume_social_post(jid)
    (store.job_dir(jid) / "cancel_requested").touch()
    job = store.claim_next_job()
    result = runner.run(job)
    assert result["cancelled"] and result["rendered"] == 0
    with ZipFile(result["zip_path"]) as archive:
        assert archive.namelist() == ["manifest.csv"]
    store.finish_job(jid, store.STATUS_CANCELLED, result=result)
    assert store.resume_social_post(jid)
    finished = runner.run(store.claim_next_job())
    assert not finished["cancelled"] and finished["rendered"] == 1


@pytest.mark.parametrize("delivery", ["files", "chunks"])
def test_drive_delivery_checkpoints_and_local_fallback(db, monkeypatch, delivery):
    monkeypatch.setattr(config, "DRIVE_UPLOAD_CONCURRENCY", 2)
    uploads = Barrier(2, timeout=10)
    o = dict(plan.defaults(), delivery=delivery, chunk_size=1, drive_folder="dest")
    jid = runner.enqueue(planned([dict(excel.SAMPLE, _row=2), dict(excel.SAMPLE, _row=3)], o), pools(), o, "drive")
    published = {}
    monkeypatch.setattr(drive, "ensure_path", lambda _: "dest")

    def publish(path, folder, name):
        assert folder == "dest" and drive._configured_target() == "dest"
        if not published:
            uploads.wait()
        if name in ("post_0003.png", "posts_002.zip") and name not in published:
            published[name] = None
            raise drive.DriveError("offline")
        published[name] = path.read_bytes()
        return {"id": name}

    monkeypatch.setattr(drive, "upload_verified", publish)
    job = store.claim_next_job()
    partial = runner.run(job)
    assert partial["rendered"] == 2 and partial["upload_failed"] == 1 and Path(partial["zip_path"]).is_file()
    first = "post_0002.png" if delivery == "files" else "posts_001.zip"
    first_bytes = published[first]
    finished = runner.run(job)
    assert finished["uploaded"] == 2 and not finished.get("error") and "zip_path" not in finished
    assert published[first] is first_bytes
    assert published["manifest.csv"] == Path(finished["log_path"]).read_bytes()
    if delivery == "chunks":
        with ZipFile(BytesIO(published[first])) as archive:
            assert archive.namelist() == ["post_0002.png"]


def test_ui_preview_presets_and_submit(db, monkeypatch):
    from streamlit.testing.v1 import AppTest

    monkeypatch.setattr(config, "MAIL_TO", [])
    at = AppTest.from_file(str(ROOT / "app.py"), default_timeout=30).run()
    at.switch_page("pages/5_Social_Post_Video.py").run()
    assert not at.exception and not at.error
    assert at.session_state["sp_preview_png"].startswith(b"\x89PNG") and at.button(key="sp_submit").disabled
    at.button(key="switch_language").click().run()
    assert at.title[0].value == "批量社交帖子截图与视频生成器"
    assert at.button(key="sp_submit").label == "提交帖子生成任务"
    assert "Reddit（高亮回复）" in at.multiselect(key="sp_options_initial_platforms").options
    sample_posts = excel.workbook("Posts", excel.COLUMNS, [
        dict(excel.SAMPLE, platform="x", post_views="98.9K", post_likes="32000-38900",
             post_time="10:57 AM · Aug 21, 2026", publish_title="Childhood keepsakes",
             publish_tags="#nostalgia #plushies"),
        dict(post="Which keepsake has traveled the farthest with you?", platform="reddit",
             subreddit="nostalgia", post_name="Post Author", post_handle="post_author",
             orientation="landscape", theme="light", post_title="A question for collectors"),
    ])
    at.file_uploader(key="sp_sheet").set_value(("posts.xlsx", sample_posts, "application/octet-stream"))
    at.selectbox(key="sp_options_initial_mode").select("both").run()
    assert not at.exception and not at.error and not at.warning
    at.slider(key="sp_options_initial_scale").set_value(75)
    at.number_input(key="sp_options_initial_seconds").set_value(.2)
    at.text_input(key="sp_preset_name").set_value("Demo").run()
    at.button(key="sp_save").click().run()
    at.slider(key="sp_options_initial_scale").set_value(90).run()
    at.button(key="sp_load").click().run()
    prefix = "sp_options_" + at.session_state["sp_generation"] + "_"
    assert at.slider(key=prefix + "scale").value == 75
    at.button(key="sp_test_clip").click().run()
    assert at.get("video") and not at.error
    at.selectbox(key="sp_row").select(3).run()
    assert not at.get("video") and not at.error
    at.button(key="sp_submit").click().run()
    assert not at.exception and not at.error
    job = store.claim_next_job()
    assert job["kind"] == store.KIND_SOCIAL_POST and job["params"]["scale"] == 75
    assert len(store.list_items(job["id"])) == 2


def test_excel_time_ranges_and_largest_pool_shortage():
    rows = [dict(post="First", _row=2), dict(post="Second", comment1="A", comment2="B", _row=3),
            dict(excel.SAMPLE, _row=4, post_time="2026-08-21..2026-08-21", comment1_time="7-7m")]
    errors = []
    items = plan.plan(rows, plan.defaults(), [], [], dict(images=[], music=[], avatars=[]), "seed", errors=errors)
    assert errors[0].row == 3 and "3 distinct" in str(errors[0])
    assert [i["idx"] for i in items] == [4]
    assert "Aug 21, 2026" in items[0]["meta"]["times"]["post_time"]
    assert items[0]["meta"]["times"]["comment1_time"] == "7m"


def test_worker_keeps_failed_batch_for_manual_resume(db, monkeypatch):
    from integrations import mailer
    sent = []
    monkeypatch.setattr(mailer, "send", lambda subject, body, **kwargs: sent.append((subject, body, kwargs)))
    o = dict(plan.defaults(), mode="both", seconds=.2, email="qa@example.test")
    assets = pools()
    assets["music"] = SocialAssets.files([upload("music.wav", b"invalid audio")])
    rows = [dict(excel.SAMPLE, _row=2), dict(excel.SAMPLE, _row=3, bgm_file="music.wav")]
    jid = runner.enqueue(planned(rows, o, assets), assets, o, "resume")
    worker.run_job(store.claim_next_job())
    assert store.get_job(jid)["status"] == store.STATUS_FAILED
    first = store.videos_dir(jid) / "post_0002.mp4"
    stamp = first.stat().st_mtime_ns
    source = store.assets_dir(jid) / "music/music.wav"
    subprocess.run(["ffmpeg", "-loglevel", "error", "-y", "-f", "lavfi", "-i", "sine=frequency=400",
                    "-t", "0.2", source], check=True)
    assert store.resume_social_post(jid)
    worker.run_job(store.claim_next_job())
    assert store.get_job(jid)["status"] == store.STATUS_SUCCEEDED
    assert first.stat().st_mtime_ns == stamp and len(sent) == 2
    assert sent[-1][2]["attachments"][0].name == "manifest.csv"
    assert not store.resume_social_post(jid)


def test_audio_selection_offset_and_range():
    assets = pools()
    assets["music"] = SocialAssets.files([upload("short.mp4", b""), upload("long.wav", b"")])
    o = dict(plan.defaults(), mode="videos", duration_mode="range", duration_min=1.8,
             duration_max=2.1, bgm_mode="random", offset="random")
    r = dict(excel.SAMPLE, _row=2)
    m = planned([r], o, assets)[0]["meta"]
    assert 1.8 <= m["duration"] <= 2.1 and 0 < m["offset_fraction"] < 1
    assert m["bgm_file"] in assets["music"].paths
    o.update(duration_mode="match_bgm", bgm_mode="row")
    m = planned([dict(r, duration="3.5", bgm_file="SHORT.MP4")], o, assets)[0]["meta"]
    assert m["duration"] == 3.5 and not m["match_bgm"] and m["bgm_file"] == "short.mp4"
    o.update(bgm_mode="silent", seconds=2.8)
    m = planned([r], o, assets)[0]["meta"]
    assert m["duration"] == 2.8 and not m["bgm_file"]


def test_both_skips_individually_published_files(db, monkeypatch):
    o = dict(plan.defaults(), mode="both", seconds=.2, delivery="files")
    runner.enqueue(planned([dict(excel.SAMPLE, _row=2)], o), pools(), o, "file checkpoints")
    job = store.claim_next_job()
    monkeypatch.setattr(drive, "ensure_path", lambda _: "dest")
    calls = []

    def publish(path, folder, name):
        calls.append(name)
        if path.suffix == ".mp4" and calls.count(name) == 1:
            raise drive.DriveError("offline")
        return {"id": name}

    monkeypatch.setattr(drive, "upload_verified", publish)
    assert runner.run(job)["upload_failed"] == 1
    assert runner.run(job)["uploaded"] == 1
    assert calls == ["post_0002.png", "post_0002.mp4", "post_0002.mp4", "manifest.csv"]


def test_ui_import_activates_new_accounts_and_preserves_exclusions(db):
    from streamlit.testing.v1 import AppTest

    at = AppTest.from_file(str(ROOT / "app.py"), default_timeout=30).run()
    at.switch_page("pages/5_Social_Post_Video.py").run()
    at.file_uploader(key="sp_sheet").set_value(("rows.csv", b"post,comment1,comment2\nP,A,B", "text/csv"))
    at.file_uploader(key="sp_accounts_sheet").set_value(
        ("people.csv", b"display_name,handle\nA,a\nB,b\nC,c", "text/csv"))
    at.run()
    assert at.button(key="sp_submit").disabled
    at.button(key="sp_import").click().run()
    active = at.multiselect(key="sp_active").value
    assert len(active) == 3 and not at.error and not at.button(key="sp_submit").disabled
    at.multiselect(key="sp_active").unselect(active[0]).run()
    assert at.button(key="sp_submit").disabled
    at.file_uploader(key="sp_accounts_sheet").set_value(
        ("more.csv", b"display_name,handle\nD,d", "text/csv")).run()
    at.button(key="sp_import").click().run()
    assert not at.exception and not at.error and not at.warning
    assert active[0] not in at.multiselect(key="sp_active").value
    assert len(at.multiselect(key="sp_active").value) == 3 and not at.button(key="sp_submit").disabled
    selected = at.multiselect(key="sp_active").value
    at.switch_page("pages/1_Jobs.py").run().switch_page("pages/5_Social_Post_Video.py").run()
    assert at.multiselect(key="sp_active").value == selected
