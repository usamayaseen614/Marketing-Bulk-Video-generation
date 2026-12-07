"""Standalone batch video transform page."""
from pathlib import Path
from zipfile import BadZipFile
import random
import tempfile

import streamlit as st

import config
from i18n import language_header, option_labels, t
from jobs import store
import transform_excel as excel
import transform_presets as presets
from transform_assets import Assets
import video_transform as vt
from workspace import AUDIO_SUFFIXES, VIDEO_SUFFIXES

GROUPS = {
    "Geometry": ("Output_Aspect", "Zoom", "Crop_Top", "Crop_Bottom", "Crop_Left", "Crop_Right",
                 "Crop_Offset_Mode", "Crop_Offset_X", "Crop_Offset_Y", "Mirror", "Mirror_Prob"),
    "Audio": ("Audio_Mode", "Audio_Volume", "Audio_Pitch", "BGM_Volume", "Split_Audio",
              "Split_Audio_Chunks", "Split_Audio_Spread"),
    "Color and texture": ("Filter_Preset", "Brightness", "Contrast", "Saturation", "Gamma",
                          "Hue", "Warmth", "Sharpness", "Vignette", "Noise"),
    "Timeline and encoding": ("Trim_Start", "Trim_End", "Speed", "Output_FPS", "Strip_Metadata"),
}
UNITS = {**dict.fromkeys(("Zoom", "Crop_Top", "Crop_Bottom", "Crop_Left", "Crop_Right",
                         "Crop_Offset_X", "Crop_Offset_Y", "Mirror_Prob", "Audio_Volume", "BGM_Volume"), " (%)"),
         "Audio_Pitch": " (semitones)", "Speed": " (×)", "Trim_Start": " (s)", "Trim_End": " (s)",
         "Hue": " (°)"}
LABELS = {"Strip_Metadata": "Strip metadata", "Split_Audio_Spread": "Chunk speed spread (fraction)",
          "Audio_Mode": "Audio mode", "Output_FPS": "Output frame rate", "Crop_Offset_Mode": "Crop anchor",
          "Mirror_Prob": "Horizontal mirror probability", "BGM_Volume": "BGM volume"}
OPTIONS = {"none": "None", "original": "Original", "bw": "Black & white",
           "random_h": "Random horizontal", "mix_bgm": "Mix BGM", "replace_bgm": "Replace with BGM"}


@st.cache_data(show_spinner=False, max_entries=16)
def excel_template(paths: tuple[str, ...]) -> bytes:
    return excel.template(paths)


def show_error(exc: Exception) -> None:
    message = str(exc)
    prefix, _, detail = message.partition(": ")
    if prefix in ("Unreadable video", "Unknown or repeated columns"):
        message = t(prefix + ": {0}", detail)
    st.error(t("Unable to process this request: {0}", t(message)))


def asset_picker(music: bool) -> Assets:
    group = "music" if music else "inputs"
    modes = ["Upload files", "Google Drive folder"] if music else ["Upload files", "Upload ZIP", "Google Drive folder"]
    mode = st.radio(t("Music source" if music else "Video source"), modes, horizontal=True,
                    format_func=option_labels(modes, t), key=f"vt_source_{group}")
    if mode == "Upload files":
        files = st.file_uploader(t("Music tracks" if music else "Input videos"),
                                 type=sorted(s[1:] for s in (AUDIO_SUFFIXES if music else VIDEO_SUFFIXES)),
                                 accept_multiple_files=True, key=f"vt_files_{group}")
        return Assets.files(files)
    if mode == "Upload ZIP":
        file = st.file_uploader(t("ZIP containing videos"), type="zip", key="vt_zip")
        try:
            return Assets.zip(file) if file else Assets()
        except (BadZipFile, ValueError) as exc:
            show_error(exc)
            return Assets()
    link = st.text_input(t("Music folder link or ID" if music else "Video folder link or ID"),
                         key=f"vt_link_{group}").strip()
    if st.button(t("List music tracks" if music else "List videos"), key=f"vt_list_{group}", disabled=not link):
        try:
            assets = Assets.folder(link, "audio" if music else "video")
        except Exception as exc:
            show_error(exc)
            assets = Assets()
        st.session_state[f"vt_listing_{group}"] = (link, assets)
    old_link, assets = st.session_state.get(f"vt_listing_{group}", ("", Assets()))
    return assets if old_link == link else Assets()


def parameter_controls() -> tuple[dict, int]:
    records = presets.records()
    with st.expander(t("Named transform presets")):
        by_id = {r["id"]: r for r in records}
        names = {r["id"]: t(r["name"]) if r["builtin"] else r["name"] for r in records}
        preset_id = st.selectbox(t("Preset"), list(by_id), format_func=names.__getitem__, key="vt_preset")
        current = by_id[preset_id]
        load, delete = st.columns(2)
        if load.button(t("Load preset"), key="vt_load"):
            for k, value in current["settings"].items():
                if k in vt.NUMBERS:
                    st.session_state[f"vt_{k}"] = tuple(value)
                elif k in vt.FLAGS or k in vt.CHOICES:
                    st.session_state[f"vt_{k}"] = value
            st.session_state["vt_variants"] = current["variants"]
        if delete.button(t("Delete preset"), disabled=current["builtin"], key="vt_delete"):
            presets.delete(current["id"])
            st.rerun()
        name = st.text_input(t("Preset name"), key="vt_preset_name")
        save = st.button(t("Save preset"), key="vt_save", disabled=not name.strip())
    variants = st.number_input(t("Variants per input video"), min_value=1, key="vt_variants")
    st.caption(t("Set both handles to the same value for a fixed setting. Each output samples its own ranges and choices."))
    settings = vt.defaults()
    for title, fields in GROUPS.items():
        with st.expander(t(title)):
            columns = st.columns(2)
            for i, k in enumerate(fields):
                col = columns[i % 2]
                label = t(LABELS.get(k, k.replace("_", " ").capitalize()) + UNITS.get(k, ""))
                key = f"vt_{k}"
                if k in vt.NUMBERS:
                    s = vt.NUMBERS[k]
                    st.session_state.setdefault(key, (s.default, s.default))
                    settings[k] = col.slider(label, s.low, s.high, step=s.step, key=key)
                elif k in vt.FLAGS:
                    st.session_state.setdefault(key, vt.FLAGS[k])
                    settings[k] = col.checkbox(label, key=key)
                else:
                    choices = vt.CHOICES[k]
                    labels = option_labels(choices, lambda v: t("Original footage") if k == "Filter_Preset" and v == "none"
                                           else t(OPTIONS.get(v, v.capitalize())))
                    st.session_state.setdefault(key, [choices[0]])
                    settings[k] = col.multiselect(label, choices, format_func=labels, key=key)
    if any(not settings[k] for k in vt.CHOICES):
        st.warning(t("Select at least one option in each parameter list."))
        st.stop()
    vt.validate_crop(settings)
    if save:
        try:
            presets.save(name, settings, variants)
        except ValueError as exc:
            show_error(exc)
        else:
            st.rerun()
    return settings, variants


def preview(inputs: Assets, music: Assets, plan: excel.Plan, settings: dict) -> None:
    with st.expander(t("Preview a transformation")):
        if not inputs.paths:
            st.caption(t("Load a video to preview it."))
            return
        path = st.selectbox(t("Preview video"), inputs.paths, key="vt_preview_source")
        tasks = {task.output: task for task in plan.tasks if task.source == path}
        task = tasks[st.selectbox(t("Output variant"), tasks, key="vt_preview_variant")] if tasks else None
        timestamp = st.number_input(t("Source timestamp (seconds)"), min_value=0., value=0., step=.1, key="vt_at")
        a, b, c = st.columns(3)
        frames = a.button(t("Preview frames"), key="vt_frames")
        roll = b.button(t("🎲 Re-roll random sample"), key="vt_roll")
        clip = c.button(t("Render 5s preview clip (with audio)"), key="vt_clip")
        if roll or "vt_preview_seed" not in st.session_state:
            st.session_state.vt_preview_seed = random.randrange(2**53)
        selected = task or excel.Task(path, "", 1, settings)
        # Include upload identities so replacing a file under the same name clears the preview.
        signature = (path, selected.output, selected.settings, timestamp, st.session_state.vt_preview_seed,
                     [getattr(f, "file_id", None) for f in (*inputs.uploads.values(), *music.uploads.values())],
                     getattr(inputs.archive, "file_id", None), inputs.remote, music.remote)
        saved = st.session_state.get("vt_preview_result", {})
        if signature != saved.get("signature"):
            saved = {}
        if frames or roll or clip:
            seed = f"{st.session_state.vt_preview_seed}/{selected.source}/{selected.output}"
            params = next(excel.job_items([selected], seed, music.paths))["meta"]["params"]
            with tempfile.TemporaryDirectory() as scratch:
                folder = Path(scratch)
                source = folder / "inputs" / path
                inputs.write(folder / "inputs", [path])
                media = vt.probe(source)
                before, after = vt.preview_frames(source, folder, media, params, timestamp)
                saved.update(signature=signature, params=params, before=before, after=after)
                if clip:
                    track = params["BGM_Track"]
                    if track:
                        music.write(folder / "music", [track])
                    output = folder / "preview.mp4"
                    vt.render(source, output, params, media, folder / "music" / track if track else None,
                              preview_at=timestamp)
                    saved["clip"] = output.read_bytes()
                st.session_state.vt_preview_result = saved
        if saved:
            left, right = st.columns(2)
            left.image(saved["before"], caption=t("Before"))
            right.image(saved["after"], caption=t("After"))
            if saved.get("clip"):
                st.video(saved["clip"])
            st.json(saved["params"], expanded=False)


def page() -> None:
    st.title(t("🎞️ Batch Video Transform"))
    inputs = asset_picker(False)
    with st.expander(t("Background music pool")):
        music = asset_picker(True)
    settings, variants = parameter_controls()
    st.subheader(t("Parameter sheet"))
    st.download_button(t("Download Excel template"), excel_template(tuple(inputs.paths)), "transform_template.xlsx",
                       "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet", key="vt_template")
    file = st.file_uploader(t("Optional parameter sheet (.xlsx or .csv)"), type=["csv", "xlsx"], key="vt_sheet")
    rows = excel.read_sheet(file.getvalue(), file.name) if file else None
    unlisted = st.checkbox(t("Also process videos not listed in Excel using page defaults"),
                           disabled=rows is None, key="vt_unlisted")
    flatten = st.checkbox(t("Flatten output into a single folder"), key="vt_flatten")
    plan = excel.expand(inputs.paths, settings, variants, rows, unlisted, flatten, music.paths)
    if plan.warnings:
        st.caption(t("Rows with warnings are excluded from the job."))
    for line, column, raw, reason in plan.warnings:
        st.warning(t("Row {0} · {1} · {2} — {3}", line, column, raw, t(reason)))
    st.caption(t("{0} input videos · {1} matched by sheet · {2} output videos",
                 len(inputs.paths), len(plan.matched), len(plan.tasks)))
    try:
        preview(inputs, music, plan, settings)
    except Exception as exc:
        show_error(exc)
    st.subheader(t("Delivery"))
    modes = ["Local ZIP download", "Google Drive folder"]
    destination = st.radio(t("Output destination"), modes, format_func=option_labels(modes, t),
                           horizontal=True, key="vt_destination")
    delivery, link, chunk = "local", "", 100
    if destination == modes[1]:
        link = st.text_input(t("Destination folder link or ID (optional)"), key="vt_destination_link").strip()
        modes = {"files": "Individual MP4 files", "chunks": "Chunked ZIP archives"}
        delivery = st.radio(t("Drive upload mode"), list(modes), format_func=option_labels(modes, lambda k: t(modes[k])),
                            horizontal=True, key="vt_mode")
        if delivery == "chunks":
            chunk = st.number_input(t("Videos per ZIP"), min_value=1, value=100, key="vt_chunk")
    label = st.text_input(t("Batch name (optional)"), key="vt_label")
    email = st.text_input(t("Notification email (optional)"), key="vt_email")
    needs_music = any(set(task.settings["Audio_Mode"]) & {"replace_bgm", "mix_bgm"} for task in plan.tasks)
    missing_music = needs_music and not music.paths
    if missing_music:
        st.warning(t("Select a music track."))
    missing_target = delivery != "local" and not config.drive_configured(link)
    if missing_target:
        st.warning(t("Enter a Drive destination or configure one on the Setup page."))
    if st.button(t("Queue transform job"), key="vt_submit", type="primary",
                 disabled=not plan.tasks or missing_music or missing_target):
        jid = store.new_job_id()
        items = list(excel.job_items(plan.tasks, jid, music.paths))
        store.make_job_dirs(jid)
        try:
            for group, pool, names in (
                ("inputs", inputs, {i["meta"]["source"] for i in items}),
                ("music", music, {i["meta"]["params"]["BGM_Track"] for i in items} - {""}),
            ):
                if not pool.remote:
                    pool.write(store.assets_dir(jid) / group, names)
            store.create_job(store.KIND_TRANSFORM, {"delivery": delivery, "drive_folder": link, "chunk_size": chunk,
                             "total": len(items), "inputs": inputs.remote, "music": music.remote},
                             label=label, notify_email=email.strip(), items=items, job_id=jid)
        except Exception:
            store.cleanup_job_dir(jid)
            raise
        st.success(t("Queued {0} videos. Open Jobs to follow progress and download results.", len(items)))
        st.page_link("pages/1_Jobs.py", label=t("Jobs"), icon="📋")


st.set_page_config(page_title=t("Video Transform"), page_icon="🎞️", layout="wide")
language_header()
store.init_db()
try:
    page()
except Exception as exc:
    show_error(exc)
