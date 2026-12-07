"""
ui_common.py — Streamlit helpers shared by app.py and the pages/.

Anything importing streamlit lives here rather than in results.py or
workspace.py, which the headless worker imports.
"""

from __future__ import annotations

import time
import uuid
from pathlib import Path

import streamlit as st

from i18n import t
from streamlit import config as st_config

import config

# Older workers/UI releases moved oversized result ZIPs here.
STATIC_DOWNLOADS = config.STATIC_DOWNLOADS
MAX_DOWNLOAD_BYTES = 128 * 1024 * 1024


def get_session_id() -> str:
    """Stable id for this browser session."""
    if "session_id" not in st.session_state:
        st.session_state["session_id"] = uuid.uuid4().hex[:12]
    return st.session_state["session_id"]


def static_serving_enabled() -> bool:
    try:
        return bool(st_config.get_option("server.enableStaticServing"))
    except Exception:  # noqa: BLE001 — option missing on old Streamlit
        return False


def ensure_static_dir() -> None:
    if static_serving_enabled():
        STATIC_DOWNLOADS.mkdir(parents=True, exist_ok=True)


# Files at or below this download in one click, with their bytes cached.
# Above it, the download is gated behind an explicit click instead — see
# offer_file_download.
INLINE_DOWNLOAD_LIMIT = 25 * 1024 * 1024


def _human_size(n: int) -> str:
    if n < 1024:
        return f"{n} B"
    if n < 1024 * 1024:
        return f"{n / 1024:.0f} KB"
    return f"{n / 1024 / 1024:.1f} MB"


def human_bytes(n: float) -> str:
    """1.2 GB, 340 MB, 12 KB — for progress text, where _human_size's MB
    ceiling reads badly on an 18 GB promo set."""
    n = float(n)
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024 or unit == "GB":
            return f"{n:.0f} {unit}" if unit in ("B", "KB") else f"{n:.1f} {unit}"
        n /= 1024
    return f"{n:.1f} GB"


class ByteProgress:
    """An st.progress bar driven by byte counts.

    The instance is the callback: pass it as `progress=` to
    workspace.stage_uploads or presets.save, which call it with each chunk's
    size. Redraws are throttled — an 18 GB staging reports in 8 MB chunks, and
    two thousand websocket messages in a minute make the page lag behind the
    work it is describing."""

    _MIN_REDRAW_SECONDS = 0.25

    def __init__(self, total: int, text: str):
        self.total = max(0, int(total))
        self.done = 0
        self.text = text
        self._started = time.monotonic()
        self._last_draw = 0.0
        self._bar = st.progress(0.0, text=t(self._label()))

    def __call__(self, n_bytes: int) -> None:
        self.done += int(n_bytes)
        self._draw()

    def phase(self, text: str) -> None:
        """Change the caption without resetting the count (one bar, several
        steps)."""
        self.text = text
        self._draw(force=True)

    def clear(self) -> None:
        self._bar.empty()

    def _draw(self, force: bool = False) -> None:
        now = time.monotonic()
        if not force and now - self._last_draw < self._MIN_REDRAW_SECONDS:
            return
        self._last_draw = now
        fraction = 1.0 if not self.total else min(1.0, self.done / self.total)
        self._bar.progress(fraction, text=self._label())

    def _label(self) -> str:
        if not self.total:
            return t(self.text)
        pct = min(100, int(100 * self.done / self.total))
        label = t("{0} — {1} of {2} ({3}%)", t(self.text),
                  human_bytes(self.done), human_bytes(self.total), pct)
        elapsed = time.monotonic() - self._started
        if self.done and elapsed > 2 and self.done < self.total:
            rate = self.done / elapsed
            label += (t(" · {0}/s · about {1} left", human_bytes(rate), human_duration((self.total - self.done) / rate)))
        return label


def human_duration(seconds: float) -> str:
    seconds = max(0, int(seconds))
    if seconds < 60:
        return t("{0}s", seconds)
    if seconds < 3600:
        return t("{0} min", seconds // 60)
    return t("{0}h {1:02d}m", seconds // 3600, seconds % 3600 // 60)


@st.cache_data(show_spinner=False, max_entries=16)
def _cached_bytes(path: str, mtime: float, size: int) -> bytes:
    """Read a file once and keep it.

    st.download_button needs its payload at render time, and the Jobs page
    reruns on a 5-second timer — so without this, every finished job's file was
    re-read on every rerun. Keyed on mtime and size so a rebuilt file is picked
    up rather than served stale."""
    return Path(path).read_bytes()


def offer_file_download(path: Path, slug: str, label: str,
                        mime: str = "application/octet-stream",
                        file_name: str | None = None) -> None:
    """Download control for a job artifact.

    Small files (manifests, caption sheets) download on ONE click, with their
    bytes cached so repeated reruns cost nothing. Only genuinely large files
    are gated behind a confirm step, because reading a multi-GB ZIP into memory
    is worth an extra click and a few kilobytes is not."""
    label = t(label)
    path = Path(path)
    if not path.is_file():
        return
    stat = path.stat()
    size_label = _human_size(stat.st_size)

    if stat.st_size <= INLINE_DOWNLOAD_LIMIT:
        st.download_button(
            f"{label} ({size_label})",
            data=_cached_bytes(str(path), stat.st_mtime, stat.st_size),
            file_name=file_name or path.name, mime=mime,
            key=f"dl_{slug}",
        )
        return

    state_key = f"want_dl_{slug}"
    if not st.session_state.get(state_key):
        if st.button(f"{label} ({size_label})", key=f"ask_{slug}"):
            st.session_state[state_key] = True
            st.rerun()
        return
    st.download_button(
        t(label), data=path.read_bytes(),
        file_name=file_name or path.name, mime=mime,
        key=f"dlbig_{slug}",
    )


def offer_zip_download(zip_path: Path, slug: str, label: str = "⬇️ Download all videos (ZIP)") -> None:
    """Offer a ZIP in bounded reads. Split volumes can be opened with 7-Zip."""
    zip_path = Path(zip_path)
    size = zip_path.stat().st_size
    label = t(label)
    if not st.session_state.get(f"want_zip_{slug}"):
        if st.button(t("{0} ({1:.1f} MB)", label, size / 1024**2),
                     key=f"askzip_{slug}", type="primary"):
            st.session_state[f"want_zip_{slug}"] = True
            st.rerun()
        return

    filename = zip_path.name
    offset = 0
    parts = (size + MAX_DOWNLOAD_BYTES - 1) // MAX_DOWNLOAD_BYTES
    if parts > 1:
        st.caption(t("Download all {0} parts into one folder, then open the .001 file with 7-Zip.", parts))
        part = st.number_input(t("ZIP part"), 1, parts, key=f"zip_part_{slug}")
        offset = (part - 1) * MAX_DOWNLOAD_BYTES
        filename += f".{part:03d}"

    with zip_path.open("rb") as archive:
        archive.seek(offset)
        data = archive.read(MAX_DOWNLOAD_BYTES)
    st.download_button(label, data=data, file_name=filename, key=f"dlzip_{slug}",
                       mime="application/octet-stream" if parts > 1 else "application/zip",
                       type="primary")
