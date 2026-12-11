"""Standalone social post batch generator."""
from datetime import date
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4

from PIL import Image, ImageDraw
import streamlit as st

import config
from i18n import language_header, option_labels, t
from jobs import store
from jobs.runners.social_post import enqueue
import social_post_accounts as accounts
from social_post_assets import SocialAssets, IMAGES, MUSIC, stage
import social_post_excel as excel
import social_post_plan as planner
import social_post_presets as presets
from social_post_renderer import screenshots, video_frame, encode

LABELS = {"x": "X (Twitter)", "instagram": "Instagram", "reddit": "Reddit", "reddit_highlight": "Reddit (Highlighted)",
          "dark": "Dark", "light": "Light",
          "images": "PNG images", "videos": "MP4 videos", "both": "PNG and MP4",
          "portrait": "Portrait (1080 × 1920)", "landscape": "Landscape (1920 × 1080)",
          "round_robin": "Round robin", "random": "Random", "fixed": "Fixed", "range": "Random range",
          "match_bgm": "Match BGM length", "row": "Per-row Excel track", "silent": "Silent",
          "start": "Beginning", "local": "Local ZIP download", "files": "Individual Drive files",
          "chunks": "Chunked Drive ZIPs"}
METRIC_LABELS = dict(post_views="Post views", post_likes="Post likes", post_comments="Post replies",
                     post_reposts="Post reposts", post_bookmarks="Post bookmarks",
                     comment1_likes="Comment 1 likes", comment2_likes="Comment 2 likes",
                     comment1_replies="Comment 1 replies", comment2_replies="Comment 2 replies")
MIME = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"


def error_message(exc):
    if isinstance(exc, planner.RowError):
        return t(exc.message, exc.row, error_message(exc.detail))
    if isinstance(exc, excel.InputError):
        return t(exc.message, *exc.values)
    return t("Unable to process this request: {0}", str(exc))


def picker(group, title, suffixes):
    modes = ["Upload files", "Upload ZIP", "Google Drive folder"]
    mode = st.radio(t("Asset source"), modes, format_func=option_labels(modes, t), horizontal=True,
                    key=f"sp_source_{group}")
    if mode == modes[0]:
        files = st.file_uploader(t(title), type=sorted(s[1:] for s in suffixes), accept_multiple_files=True,
                                 key=f"sp_upload_{group}")
        return SocialAssets.files(files)
    if mode == modes[1]:
        file = st.file_uploader(t(title), type="zip", key=f"sp_zip_{group}")
        return SocialAssets.zip(file, suffixes) if file else SocialAssets()
    link = st.text_input(t("Source folder link or ID"), key=f"sp_folder_{group}").strip()
    key = f"sp_listing_{group}"
    if st.button(t("List folder files"), disabled=not link, key=f"sp_list_{group}"):
        st.session_state.pop(key, None)
        pool = SocialAssets.folder(link, "soundtrack" if group == "music" else "social_image")
        st.session_state[key] = link, pool
    old, pool = st.session_state.get(key, ("", SocialAssets()))
    if link and link == old:
        st.caption(t("{0} matching files", len(pool.paths)))
        return pool
    return SocialAssets()


def account_controls():
    pool = accounts.AccountPool()
    people = pool.records()
    by_id = {r["id"]: r for r in people}
    with st.expander(t("Manage account pool")):
        selected = st.selectbox(t("Account to edit"), ["", *by_id],
                                format_func=option_labels(["", *by_id], lambda k: by_id[k]["handle"] if k else t("New account")),
                                key="sp_edit")
        rec = by_id.get(selected, {})
        key = "sp_editor_" + selected + st.session_state.get("sp_editor_generation", "")
        name = st.text_input(t("Display name"), rec.get("display_name", ""), key=key + "_name")
        handle = st.text_input(t("Handle"), rec.get("handle", ""), key=key + "_handle")
        group = st.text_input(t("Account group"), rec.get("group", "default"), key=key + "_group")
        badge = st.checkbox(t("Verified account"), rec.get("verified", False), key=key + "_badge")
        photo = st.file_uploader(t("Account avatar"), type=sorted(s[1:] for s in IMAGES), key=key + "_avatar")
        if photo or rec.get("avatar_path"):
            st.image(photo or rec["avatar_path"], width=64)
        remove = st.checkbox(t("Remove saved avatar"), disabled=not rec.get("avatar_path"), key=key + "_remove")
        a, b = st.columns(2)
        if a.button(t("Save account"), key="sp_save_account"):
            pool.save(name, handle, group, badge, selected or None, photo, remove)
            st.session_state["sp_editor_generation"] = uuid4().hex
            st.rerun()
        if b.button(t("Delete account"), disabled=not selected, key="sp_delete_account"):
            pool.delete(selected)
            st.rerun()
        st.download_button(t("Download account import template"), accounts.template(), "accounts.xlsx", MIME,
                           key="sp_account_template")
        sheet = st.file_uploader(t("Account CSV or Excel"), type=["csv", "xlsx"], key="sp_accounts_sheet")
        st.caption(t("Avatar images are shared by account imports and worksheet avatar columns."))
        avatar_pool = picker("avatars", "Avatar images", IMAGES)
        if st.button(t("Import accounts"), disabled=not sheet, key="sp_import"):
            pool.import_table(sheet.getvalue(), sheet.name, avatar_pool)
            st.rerun()
    groups = sorted({r["group"] for r in people})
    selected_groups = st.multiselect(t("Account groups"), groups, placeholder=t("All account groups"),
                                     key="sp_groups")
    eligible = [r["id"] for r in people if not selected_groups or r["group"] in selected_groups]
    excluded = set(st.session_state.get("sp_excluded_accounts", ()))
    if "sp_active" not in st.session_state or eligible != st.session_state.get("sp_previous_eligible"):
        st.session_state["sp_active"] = [key for key in eligible if key not in excluded]
        st.session_state["sp_previous_eligible"] = eligible
    active = st.multiselect(t("Active accounts"), eligible,
                            format_func=lambda k: f"{by_id[k]['display_name']} (@{by_id[k]['handle']})",
                            key="sp_active")
    st.session_state["sp_excluded_accounts"] = (excluded - set(eligible)) | (set(eligible) - set(active))
    return people, active, avatar_pool


class Controls:
    """Use a new set of widget keys when loading a preset, with one default per widget."""
    def __init__(self):
        self.settings = {**planner.defaults(), **st.session_state.get("sp_loaded", {})}
        self.prefix = "sp_options_" + st.session_state.get("sp_generation", "initial") + "_"

    def choice(self, key, label, values):
        self.settings[key] = st.selectbox(t(label), values, index=values.index(self.settings[key]),
                                          format_func=option_labels(values, lambda k: t(LABELS[k])),
                                          key=self.prefix + key)
        return self.settings[key]

    def number(self, key, label, minimum):
        self.settings[key] = st.number_input(t(label), min_value=minimum, value=self.settings[key],
                                             key=self.prefix + key)

    def text(self, key, label):
        self.settings[key] = st.text_input(t(label), self.settings[key], key=self.prefix + key)

    def slider(self, key, label, lo, hi):
        self.settings[key] = st.slider(t(label), lo, hi, self.settings[key], key=self.prefix + key)


def preset_picker():
    records = {r["id"]: r for r in presets.records()}
    if records:
        selected = st.selectbox(t("Preset"), records.keys(), format_func=lambda k: records[k]["name"],
                                key="sp_preset")
        a, b = st.columns(2)
        if a.button(t("Load preset"), key="sp_load"):
            st.session_state["sp_loaded"] = records[selected]["settings"]
            st.session_state["sp_generation"] = uuid4().hex
            st.rerun()
        if b.button(t("Delete preset"), key="sp_delete"):
            presets.delete(selected)
            st.rerun()


def metric_controls(c):
    o = c.settings
    with st.expander(t("Engagement and timestamps")):
        for key, label in METRIC_LABELS.items():
            lo, hi = planner.metric_range(o[key])
            mode, left, right = st.columns([2, 1, 1])
            choices = ["fixed", "range"]
            selected = mode.selectbox(t(label), choices, index=int(lo != hi),
                                      format_func=option_labels(choices, lambda k: t(LABELS[k])),
                                      key=c.prefix + key + "_mode")
            low = left.number_input(t("Minimum" if selected == "range" else "Value"), 0, value=lo,
                                    key=c.prefix + key + "_lo")
            if selected == "range":
                high = right.number_input(t("Maximum"), 0, value=hi, key=c.prefix + key + "_hi")
                o[key] = f"{low}-{high}"
            else:
                o[key] = str(low)
        if c.choice("post_time_mode", "Post timestamp mode", ["fixed", "range"]) == "fixed":
            c.text("post_time", "X timestamp")
            c.text("relative_time", "Instagram / Reddit relative time")
        else:
            for key, label in (("date_min", "First date"), ("date_max", "Last date")):
                o[key] = st.date_input(t(label), date.fromisoformat(o[key]), key=c.prefix + key).isoformat()
        for slot, label in (("comment1", "Comment 1 time"), ("comment2", "Comment 2 time")):
            if c.choice(slot + "_time_mode", label, ["fixed", "range"]) == "fixed":
                c.text(slot + "_time", "Relative time")
            else:
                c.number(slot + "_minutes_min", "Minimum age (minutes)", 0)
                c.number(slot + "_minutes_max", "Maximum age (minutes)", 0)


def video_controls(c):
    c.choice("orientation", "Video orientation", ["portrait", "landscape"])
    c.slider("scale", "Content scale (%)", 60, 100)
    mode = c.choice("duration_mode", "Video duration", ["fixed", "range", "match_bgm"])
    if mode == "range":
        c.number("duration_min", "Minimum duration (s)", 0.1)
        c.number("duration_max", "Maximum duration (s)", 0.1)
    else:
        c.number("seconds", "Silent fallback duration (s)" if mode == "match_bgm" else "Duration (s)", 0.1)
    with st.expander(t("Background music pool")):
        music = picker("music", "Audio or video soundtracks", MUSIC)
        st.caption(t("A bgm_file cell selects the soundtrack for that row. Blank cells use the batch selection."))
        mode = c.choice("bgm_mode", "BGM selection", ["silent", "random", "fixed", "row"])
        if mode == "fixed":
            tracks = music.paths
            previous = c.settings["track"]
            if previous and previous not in tracks:
                tracks = [previous, *tracks]
            c.settings["track"] = st.selectbox(t("Music track"), tracks,
                                               index=tracks.index(previous) if previous in tracks else 0,
                                               key=c.prefix + "track") or ""
        c.choice("offset", "Audio start offset", ["start", "random"])
        c.slider("volume", "BGM volume (%)", 0, 200)
        c.number("fade_in", "Fade in (s)", 0.0)
        c.number("fade_out", "Fade out (s)", 0.0)
    return music


def preview(items, pools, o):
    by_row = {i["idx"]: i for i in items}
    idx = st.selectbox(t("Preview Excel row"), list(by_row), key="sp_row")
    item = by_row[idx]
    m = item["meta"]
    sources = [(key, [(name, getattr(f, "file_id", "")) for name, f in p.uploads.items()],
                getattr(p.archive, "file_id", ""), p.remote) for key, p in pools.items()]
    signature = (m, sources)
    # Screenshot preview only needs visual assets, even if the music library is remote.
    with TemporaryDirectory() as tmp:
        root = Path(tmp)
        png = root / "preview.png"
        if st.session_state.get("sp_preview_key") != signature:
            stage([dict(item, meta=dict(m, bgm_file=""))], pools, root)
            with screenshots() as capture:
                capture(m, root, png)
            st.session_state["sp_preview_png"] = png.read_bytes()
            st.session_state["sp_preview_key"] = signature
        data = st.session_state["sp_preview_png"]
        with Image.open(BytesIO(data)) as img:
            st.image(data, caption=f"{img.width} × {img.height} px", width=360)
        if o["mode"] == "images":
            return
        frame = video_frame(BytesIO(data), m["orientation"], o["scale"])
        guide = st.checkbox(t("Show TikTok safe zone guide"), key="sp_safe")
        display = frame.copy()
        if guide:
            w, h = frame.size
            ImageDraw.Draw(display).rectangle((w * .07, h * .1, w * .83, h * .78), outline="#33e1ca", width=5)
        st.image(display, caption=f"{frame.width} × {frame.height} px", width=360)
        clip_key = (signature, o["volume"], o["fade_in"], o["fade_out"], o["scale"])
        if st.button(t("Render test MP4 with selected audio"), key="sp_test_clip"):
            music = None
            if m["bgm_file"]:
                pools["music"].write(root / "music", [m["bgm_file"]])
                music = root / "music" / m["bgm_file"]
            path = root / "frame.png"
            frame.save(path)
            encode(path, root / "test.mp4", m, o, music)
            st.session_state["sp_clip"] = (clip_key, (root / "test.mp4").read_bytes())
        cached_key, clip = st.session_state.get("sp_clip", (None, None))
        if cached_key == clip_key:
            st.video(clip)


def page():
    st.title(t("Batch Social Post Screenshot & Video Generator"))
    st.download_button(t("Download standard Excel template"), excel.template(), "social_posts.xlsx", MIME,
                       key="sp_template")
    file = st.file_uploader(t("Post worksheet (.xlsx or .csv)"), type=["xlsx", "csv"], key="sp_sheet")
    rows = excel.read_sheet(file.getvalue(), file.name) if file else [dict(excel.SAMPLE, _row=2)]
    if file:
        st.caption(t("{0} nonempty posts", len(rows)))
    with st.expander(t("Saved presets")):
        preset_picker()
    people, active, avatars = account_controls()
    c = Controls()
    o = c.settings
    o["platforms"] = st.multiselect(t("Platforms"), planner.PLATFORMS, default=o["platforms"],
                                    format_func=option_labels(planner.PLATFORMS, lambda k: t(LABELS[k])),
                                    key=c.prefix + "platforms")
    c.choice("distribution", "Platform distribution", ["round_robin", "random"])
    c.choice("theme", "Screenshot theme", ["dark", "light"])
    c.text("subreddits", "Subreddit or comma-separated pool")
    c.text("seed", "Random seed (optional)")
    with st.expander(t("Instagram post images")):
        images = picker("images", "Post images", IMAGES)
    metric_controls(c)
    c.choice("mode", "Export mode", ["images", "videos", "both"])
    music = video_controls(c) if o["mode"] != "images" else SocialAssets()
    pools = dict(images=images, avatars=avatars, music=music)
    st.subheader(t("Delivery"))
    delivery = c.choice("delivery", "Output destination", ["local", "files", "chunks"])
    if delivery != "local":
        c.text("drive_folder", "Destination folder link or ID (optional)")
        if delivery == "chunks":
            c.number("chunk_size", "Posts per ZIP", 1)
    c.text("email", "Notification email (optional)")
    label = st.text_input(t("Batch name (optional)"), key="sp_label")
    with st.expander(t("Save current settings")):
        name = st.text_input(t("Preset name"), key="sp_preset_name")
        if st.button(t("Save preset"), key="sp_save"):
            presets.save(name, o)
            st.rerun()
    seed = o["seed"] or st.session_state.setdefault("sp_batch_seed", uuid4().hex)
    errors = []
    items = planner.plan(rows, o, people, active, {k: p.paths for k, p in pools.items()}, seed, errors=errors)
    if errors:
        st.error(error_message(errors[0]))
        if len(errors) > 1:
            with st.expander(t("{0} rows need attention", len(errors))):
                for issue in errors:
                    st.write(error_message(issue))
    if items:
        st.subheader(t("Single-row preview"))
        if not file:
            st.caption(t("Showing the template example. Upload a worksheet to queue a batch."))
        preview(items, pools, o)
    missing_target = delivery != "local" and not config.drive_configured(o["drive_folder"])
    if missing_target:
        st.warning(t("Enter a Drive destination or configure one on the Setup page."))
    if st.button(t("Queue social post batch"), key="sp_submit", type="primary",
                 disabled=not file or not items or bool(errors) or missing_target):
        enqueue(items, pools, o, label or Path(file.name).stem)
        st.success(t("Queued {0} posts. Open Jobs to follow progress and download results.", len(items)))
        st.page_link("pages/1_Jobs.py", label=t("Jobs"), icon="📋")


st.set_page_config(page_title=t("Social Post Generator"), page_icon="💬", layout="wide")
language_header()
store.init_db()
try:
    page()
except Exception as exc:
    st.error(error_message(exc))
