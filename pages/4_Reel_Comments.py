"""Queue videos with the actual Android Instagram comment sheet."""
import os
from urllib.parse import urlsplit
from zipfile import BadZipFile
from xml.etree.ElementTree import ParseError

import streamlit as st
import streamlit.components.v1 as components
from openpyxl.utils.exceptions import InvalidFileException

import ui_common
from i18n import language_header, option_labels, t
from jobs import reel_device, reel_inputs, store

st.set_page_config(page_title=t("Reel comment videos"), page_icon="📱", layout="wide")
language_header()
st.title(t("Reel comment videos"))
store.init_db()

viewer = os.environ.get("BVG_REEL_VIEWER_URL")
ready = False
if os.environ.get("BVG_REEL_ANDROID_HOST"):
    if not viewer:
        panel = urlsplit(st.context.url)
        viewer = f"{panel.scheme}://{panel.netloc}/android/"
    try:
        ready = reel_device.adb("shell", "getprop", "sys.boot_completed", timeout=3).strip() == b"1"
    except RuntimeError:
        pass
if viewer:
    @st.dialog(t("Android"), width="large")
    def show_device():
        embed = getattr(st, "iframe", components.iframe)
        embed(viewer, height=520, tab_index=0)
        st.link_button(t("Open in a new tab"), viewer)

    if st.button(t("Connect to Android"), icon=":material/smartphone:"):
        show_device()
if not ready:
    st.warning(t("Android is starting or unavailable. Refresh to check the device."))
    st.button(t("Refresh device status"))

mode = st.radio(t("Reel links"), ["paste", "excel"], horizontal=True,
                format_func=option_labels(["paste", "excel"],
                                          lambda v: t("Paste links" if v == "paste" else "Excel workbook")),
                key="reel_link_mode")
rows = []
if mode == "paste":
    pasted = st.text_area(t("Instagram post or Reel links (one per line)"), key="reel_urls")
    rows = [(str(n), line.strip()) for n, line in enumerate(pasted.splitlines(), 1) if line.strip()]
else:
    uploaded = st.file_uploader(t("Excel file (.xlsx)"), type=["xlsx"], key="reel_xlsx")
    st.caption(t("Use a URL or Link column on the active sheet, or put links in the first column."))
    if uploaded:
        try:
            uploaded.seek(0)
            rows = list(reel_inputs.workbook_rows(uploaded))
        except (ValueError, OSError, BadZipFile, InvalidFileException, KeyError, ParseError):
            st.error(t("Could not read this Excel workbook."))

seconds = st.number_input(t("Maximum recording length in seconds"), min_value=3, max_value=175, value=175)
st.caption(t("Shorter posts use their original duration and audio."))
crop = st.checkbox(t("Crop out the status bar, reactions and reply field"), value=True,
                   key="reel_crop_controls")
if st.button(t("Queue Reel videos"), type="primary", disabled=not rows or not ready):
    items = reel_inputs.job_items(rows)
    store.create_job(store.KIND_REEL_COMMENTS, params={"crop_controls": crop, "seconds": seconds},
                     label=t("Reel comment videos ({0})", len(items)), items=items,
                     submitted_by=ui_common.get_session_id())
    st.success(t("Queued {0} link(s). You can close this page.", len(items)))
    st.page_link("pages/1_Jobs.py", label=t("Jobs"), icon="📋")
