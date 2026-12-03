"""Record the native Instagram comment sheet and its matching video in Android split screen."""
import math
import os
import re
import subprocess
import time
import xml.etree.ElementTree as ET
from io import BytesIO

from PIL import Image

from jobs import reel_media

PLAYER = "com.quislab.reelplayer"
CLIPS = f"/sdcard/Android/media/{PLAYER}"
RECORDING = "/data/local/tmp/reel-comment-recording.mp4"
AUTH_ERROR = "Instagram requires login or verification in the Android viewer."


def record(code, seconds, crop_controls, work):
    if b"ChallengeActivity" in adb("shell", "dumpsys window | grep mCurrentFocus"):
        raise RuntimeError(AUTH_ERROR)
    original, owner, duration = reel_media.prepare(code, work)
    duration = min(duration, seconds)
    adb("shell", "input", "keyevent", "KEYCODE_WAKEUP")
    adb("shell", "wm", "dismiss-keyguard")
    adb("shell", "wm", "size", "720x1900")
    adb("shell", "wm", "density", "285")
    adb("shell", "am", "force-stop", PLAYER)
    adb("shell", "mkdir", "-p", CLIPS)
    adb("push", str(work / "clip.mp4"), f"{CLIPS}/clip.mp4", timeout=120)
    try:
        sheet, pane_end = open_panes(code, owner)
        edges = comment_edges(sheet) if crop_controls else None
        expand_first_thread(sheet)
        record_display(duration, work)
        export_recording(work, original, duration, pane_end, edges)
    finally:
        adb("shell", "am", "force-stop", PLAYER)
        adb("shell", "rm", "-f", RECORDING, f"{CLIPS}/clip.mp4")


def open_panes(code, owner):
    # /p/ opens the post itself; the Reels viewer can advance to a recommendation.
    # Android 11 accepts NEW_TASK | CLEAR_TASK together as a numeric intent flag.
    adb("shell", "am", "start", "-W", "-f", "0x10008000",
        "-a", "android.intent.action.VIEW", "-d", f"https://www.instagram.com/p/{code}/",
        "-p", "com.instagram.android")
    post = wait_for(lambda r: find(r, f"Profile picture of {owner}") is not None
                    and comment_button(r) is not None, f"Could not open the post by @{owner}.")
    tap(comment_button(post))
    wait_for(lambda r: find(r, "Comments") is not None, "Instagram did not open the comment panel.")
    hide_keyboard()
    adb("shell", "am", "start", "--windowingMode", "3", "-n", f"{PLAYER}/.Player")
    time.sleep(1)
    primary = adb("shell", "am", "stack", "info", "3", "0").decode()
    match = re.search(r"bounds=\[0,0\]\[720,(\d+)\]", primary)
    if not match or f"{PLAYER}/" not in primary or "visible=true" not in primary:
        raise RuntimeError("Android could not show the Reel player in split screen.")
    lower = adb("shell", "am", "stack", "info", "4", "0")
    if b"topActivity=ComponentInfo{com.instagram.android/" not in lower:
        raise RuntimeError("Instagram left the post. Open the Android viewer to check the account.")
    pane_end = int(match[1])
    adb("shell", "input", "tap", "360", str(pane_end + 45))
    current = wait_for(lambda r: find(r, "Comments") is not None or comment_button(r) is not None,
                       "Could not find the Instagram pane.")
    if find(current, "Comments") is None:
        tap(comment_button(current))
        wait_for(lambda r: find(r, "Comments") is not None, "Instagram did not open the comment panel.")
    hide_keyboard()
    sheet = wait_for(lambda r: find(r, "Reply") is not None and composer_for(r, owner),
                     "No readable comments loaded on this post.")
    handle = by_id(sheet, "bottom_sheet_drag_handle_frame")
    if handle is not None and bounds(handle)[1] > pane_end + 50:
        adb("shell", "input", "swipe", "360", str(bounds(handle)[1] + 8), "360", str(pane_end + 20), "450")
        sheet = wait_for(lambda r: composer_for(r, owner) and find(r, "Reply") is not None
                         and by_id(r, "bottom_sheet_drag_handle_frame") is not None
                         and bounds(by_id(r, "bottom_sheet_drag_handle_frame"))[1] <= pane_end + 50,
                         "The comment panel did not finish opening.")
    return sheet, pane_end


def hide_keyboard():
    if b"mInputShown=true" in adb("shell", "dumpsys", "input_method"):
        adb("shell", "input", "keyevent", "KEYCODE_BACK")
        time.sleep(0.5)


def by_id(root, name):
    return next((n for n in root.iter("node") if n.get("resource-id", "").endswith("/" + name)), None)


def composer_for(tree, owner):
    field = by_id(tree, "layout_comment_thread_edittext")
    if field is None:
        return False
    prompt = label(field).rstrip("…. ").casefold()
    if prompt == "add a comment":
        return find(tree, f"Profile picture of {owner}") is not None
    return prompt == f"add a comment for {owner}".casefold()


def expand_first_thread(sheet):
    # Instagram draws "View ... replies" inside a canvas, outside its accessibility tree.
    reply = find(sheet, "Reply")
    x, _, _, y = bounds(reply)
    with Image.open(BytesIO(adb("exec-out", "screencap", "-p"))) as screen:
        strip = screen.crop((x, y, x + 360, y + 66)).resize((720, 132)).convert("L")
    image = BytesIO()
    strip.save(image, format="PNG")
    ocr = subprocess.run(["tesseract", "stdin", "stdout", "--psm", "6", "tsv"],
                         input=image.getvalue(), capture_output=True, check=True)
    words = [row.split("\t") for row in ocr.stdout.decode().splitlines()[1:]]
    for row in words:
        if len(row) == 12 and row[11].lower() in {"replies", "reply"} and any(
                w[:5] == row[:5] and w[11].lower() == "view" for w in words if len(w) == 12):
            adb("shell", "input", "tap", str(x + (int(row[6]) + int(row[8]) // 2) // 2),
                str(y + (int(row[7]) + int(row[9]) // 2) // 2))
            time.sleep(1)
            break


def record_display(duration, work):
    limit = math.ceil(duration) + 4
    # Both commands execute inside Android so network latency cannot delay playback.
    script = (f"screenrecord --size 720x1900 --bit-rate 8M --time-limit {limit} {RECORDING} & "
              f"pid=$!; sleep 1.5; am broadcast -a {PLAYER}.PLAY -p {PLAYER} >/dev/null; "
              f"sleep {duration+0.7:.2f}; kill -INT $pid 2>/dev/null; wait $pid")
    adb("shell", script, timeout=limit + 25)
    adb("pull", RECORDING, str(work / "screen.mp4"), timeout=120)


def comment_edges(sheet):
    handle = by_id(sheet, "bottom_sheet_drag_handle_frame")
    controls = by_id(sheet, "above_composer_views")
    if handle is None or controls is None:
        raise ValueError("Could not locate the edges of the native comment panel.")
    return bounds(handle)[1] // 2 * 2, bounds(controls)[1] // 2 * 2


def export_recording(work, original, duration, pane_end, edges):
    screen = str(work / "screen.mp4")
    stamp = reel_media.ffmpeg("-i", screen, "-t", "5", "-vf",
                              f"crop=8:8:8:{pane_end-20},signalstats,metadata=print:key=lavfi.signalstats.YAVG:file=-",
                              "-f", "null", "-")
    values = [(float(t), float(y)) for t, y in re.findall(
        r"pts_time:([\d.]+)\s+lavfi.signalstats.YAVG=([\d.]+)", stamp)]
    if not values or values[0][1] < 65:
        raise ValueError("The native player was not ready when recording began.")
    start = next((t for t, y in values if y < 35), None)
    if start is None:
        raise ValueError("The native player did not start.")
    if edges:
        sheet_y, bottom = edges
        # Remove Android's split-screen divider. The native sheet has its own handle.
        args = ["-filter_complex",
                f"[0:v]split[a][b];[a]crop=720:558:0:{pane_end-558}[top];"
                f"[b]crop=720:{bottom-sheet_y}:0:{sheet_y}[comments];[top][comments]vstack[v]",
                "-map", "[v]"]
    else:
        args = ["-map", "0:v:0"]
    reel_media.ffmpeg("-ss", str(start), "-i", screen, "-i", str(original), *args, "-map", "1:a:0?",
                      "-t", str(duration), "-r", "30", "-c:v", "libx264", "-preset", "veryfast",
                      "-crf", "18", "-c:a", "aac", "-movflags", "+faststart", str(work / "rendered.mp4"))


def adb(*args, timeout=25):
    host = os.environ.get("BVG_REEL_ANDROID_HOST")
    if not host:
        raise RuntimeError("Android is not configured on this server.")
    command = ["adb", "-H", host, "-P", "5037", "-s", "emulator-5554", *args]
    try:
        return subprocess.run(command, check=True, capture_output=True,
                              stdin=subprocess.DEVNULL, timeout=timeout).stdout
    except (OSError, subprocess.SubprocessError) as exc:
        raise RuntimeError("Android did not respond. Check the device on the Reel comment videos page.") from exc


def label(node):
    return (node.get("content-desc") or node.get("text") or "").strip()


def find(root, text):
    return next((n for n in root.iter("node") if label(n).casefold() == text.casefold()), None)


def comment_button(tree):
    for node in tree.iter("node"):
        name = node.get("resource-id", "").rsplit("/", 1)[-1]
        if name in {"row_feed_button_comment", "clips_comment_button"} or label(node) == "Comment":
            return node
    return None


def bounds(node):
    return tuple(map(int, re.findall(r"-?\d+", node.get("bounds", ""))))


def tap(node):
    left, top, right, bottom = bounds(node)
    adb("shell", "input", "tap", str((left + right) // 2), str((top + bottom) // 2))


def wait_for(predicate, error):
    deadline = time.monotonic() + 32
    while time.monotonic() < deadline:
        path = "/data/local/tmp/reel-ui.xml"
        dumped = adb("shell", "uiautomator", "dump", path)
        if b"dumped to:" in dumped:
            root = ET.fromstring(adb("exec-out", "cat", path))
            if any(label(n).casefold() in {"log in", "login", "upload a verification selfie",
                                           "enter security code", "enter confirmation code"}
                   or "confirm you're human" in label(n).casefold() for n in root.iter("node")):
                raise RuntimeError(AUTH_ERROR)
            if any(n.get("package") == "com.android.chrome" for n in root.iter("node")):
                raise RuntimeError("Instagram left the post. Open the Android viewer to check the account.")
            if predicate(root):
                return root
        time.sleep(0.6)
    raise RuntimeError(error)
