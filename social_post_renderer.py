"""Mobile post fragments, batch Chromium capture, and static 1080p composition."""
from __future__ import annotations

from base64 import b64encode
from contextlib import contextmanager
from html import escape
from io import BytesIO
import json
from math import isfinite
import re
import subprocess

from PIL import Image, ImageOps
from playwright.sync_api import sync_playwright

import config

# Filled X action glyphs use the inline symbols from x.com.
X_PATHS = {
    "reply": (
        "M1.75 10a8 8 0 0 1 8-8h4.37a8.13 8.13 0 0 1 3.93 15.24L10 21.7V18h-.07a8 8 0 0 1-8.18-8m2 0a6 6 0 0 "
        "0 6.14 6H12v2.3l5.09-2.8A6.13 6.13 0 0 0 14.12 4H9.75a6 6 0 0 0-6 6"
    ),
    "repost": (
        "M13.1 4q1.65-.01 2.71.06c.73.06 1.37.18 1.96.48a5 5 0 0 1 2.19 2.19 5 5 0 0 1 .48 1.96q.08 1.06.06 "
        "2.71v5.05l2.07-1.93 1.36 1.46-4.43 4.14-4.43-4.14 1.36-1.46 2.07 1.93V11.4c0-1.14 0-1.93-.05-2.55a3 "
        "3 0 0 0-.27-1.21 3 3 0 0 0-1.32-1.31 3 3 0 0 0-1.21-.28C15.03 6 14.24 6 13.1 6H11V4zM8.93 8.02 7.57 "
        "9.48 5.5 7.55v5.05c0 1.14 0 1.93.05 2.55.05.6.15.95.28 1.21a3 3 0 0 0 1.31 1.31c.26.14.61.23 "
        "1.22.28s1.4.05 2.54.05H13v2h-2.1q-1.64.02-2.7-.06a5 5 0 0 1-1.97-.48 5 5 0 0 1-2.18-2.19 5 5 0 0 "
        "1-.49-1.96q-.08-1.06-.06-2.7V7.54L1.43 9.48.07 8.02 4.5 3.88z"
    ),
    "heart": (
        "M17.06 3a5.7 5.7 0 0 1 4.81 3.16c.94 1.9.89 4.36-.54 6.98-1.42 2.61-4.2 5.4-8.83 "
        "8.09l-.5.29-.5-.3c-4.62-2.68-7.4-5.47-8.83-8.08S1.2 8.05 2.13 6.16a5.7 5.7 0 0 1 4.8-3.15c1.75-.09 "
        "3.56.6 5.07 2.15a6.6 6.6 0 0 1 5.06-2.15m-.1 2c-1.3-.06-2.86.55-4.15 2.3L12 8.4l-.81-1.1C9.9 5.55 "
        "8.35 4.94 7.04 5a3.7 3.7 0 0 0-3.12 2.05c-.6 1.2-.67 2.97.5 5.14 1.15 2.1 3.47 4.53 7.58 7 4.1-2.47 "
        "6.43-4.9 7.57-7 1.18-2.17 1.1-3.94.5-5.14A3.7 3.7 0 0 0 16.98 5"
    ),
    "bookmark": (
        "M18.5 7c0-.72 0-1.2-.03-1.56a2 2 0 0 0-.13-.62 1.5 1.5 0 0 0-.66-.66c-.1-.05-.26-.1-.62-.13S16.22 4 "
        "15.5 4h-7c-.72 0-1.2 0-1.56.03s-.52.08-.62.13a1.5 1.5 0 0 "
        "0-.66.66c-.05.1-.1.26-.13.62-.03.37-.03.84-.03 1.56v11.33l6.5-3.46 6.5 3.46zm2 14.67L12 17.13l-8.5 "
        "4.54V7q-.01-1.03.04-1.72c.04-.48.12-.94.34-1.37a3.5 3.5 0 0 1 1.53-1.53c.43-.22.89-.3 "
        "1.37-.34q.7-.05 1.72-.04h7q1.02-.01 1.72.04c.48.04.94.12 1.37.34.66.34 1.2.87 1.53 "
        "1.53.22.43.3.89.34 1.37q.05.7.04 1.72z"
    ),
    "views": (
        "M6 21H4V11h2zm4.66 0h-2V3h2zm4.67 0h-2v-7h2zM20 21h-2V8h2z"
    ),
    "grok": (
        "M9.27 15.29l7.978-5.897c.391-.29.95-.177 1.137.272.98 2.369.542 5.215-1.41 7.169-1.951 1.954-4.667 "
        "2.382-7.149 1.406l-2.711 1.257c3.889 2.661 8.611 2.003 11.562-.953 2.341-2.344 3.066-5.539 "
        "2.388-8.42l.006.007c-.983-4.232.242-5.924 2.75-9.383.06-.082.12-.164.179-.248l-3.301 3.305v-.01"
        "L9.267 15.292M7.623 16.723c-2.792-2.67-2.31-6.801.071-9.184 1.761-1.763 4.647-2.483 7.166-1.425"
        "l2.705-1.25a7.808 7.808 0 0 0-1.829-1A8.975 8.975 0 0 0 5.984 5.83c-2.533 2.536-3.33 6.436-1.962 "
        "9.764 1.022 2.487-.653 4.246-2.34 6.022-.599.63-1.199 1.259-1.682 1.925l7.62-6.815"
    ),
}

PATHS = {
    "share": ("M8.5 10.5l7.2-4.2M8.5 13.5l7.2 4.2"
              "M9 12a3 3 0 1 1-6 0 3 3 0 0 1 6 0Zm12-7a3 3 0 1 1-6 0 3 3 0 0 1 6 0Z"
              "m0 14a3 3 0 1 1-6 0 3 3 0 0 1 6 0Z"),
    "chevron-down": "m6 9 6 6 6-6",
    "chevron-right": "m9 5 7 7-7 7",
    "ig-comment": "M21.4 16.1a9.6 9.6 0 1 0-5.3 5.3l5.9 1-1.1-5.3Z",
    "heart": "M12 21S2 14.5 2 8.1a5.3 5.3 0 0 1 10-2.4 5.3 5.3 0 0 1 10 2.4C22 14.5 12 21 12 21Z",
    "bookmark": "M4.5 2.5h15v19L12 16.2l-7.5 5.3Z",
    "plane": "m2 3 20 .1-7.6 18-4.3-10.3L2 3Zm8.1 7.8 11.3-7.4",
    "ig-repost": "m2 8 4-4 4 4M6 4v10a4 4 0 0 0 4 4h2m10-2-4 4-4-4m4 4V10a4 4 0 0 0-4-4h-2",
    "reddit-comment": "M21.5 11.3a9.4 9.4 0 0 1-13.6 8.4l-5.9 1.5 1.8-5.5a9.4 9.4 0 1 1 17.7-4.4Z",
    "up": "m12 2 9 10h-5.5v9h-7v-9H3z",
    "down": "m12 22 9-10h-5.5V3h-7v9H3z",
    "forward": "m14 3 8 7-8 7v-5c-5 0-8 2-11 6 1-7 3-11 11-11z",
    "back": "m9 4-7 7 7 6v-4c5 0 8 1 12 6-1-7-5-10-12-10z",
    "planet": "M19 12a7 7 0 1 1-14 0 7 7 0 1 1 14 0ZM5 11c-6 5-3 7 5 4s15-8 11-8l-2.5.5",
    "award": "M18 9a6 6 0 1 1-12 0 6 6 0 1 1 12 0ZM7.5 13 4 19l4-.5 1.5 3 3-6.5M16.5 13l3.5 6-4-.5-1.5 3-3-6.5",
    "search": "M16.5 10a6.5 6.5 0 1 1-13 0 6.5 6.5 0 1 1 13 0ZM15 15l6 6",
    "collapse": "M22 12a10 10 0 1 1-20 0 10 10 0 1 1 20 0ZM7 12h10",
}

MORE = ('<svg aria-label="More" viewBox="0 0 24 24" fill="currentColor">'
        '<circle cx="12" cy="5" r="1.8"/><circle cx="12" cy="12" r="1.8"/>'
        '<circle cx="12" cy="19" r="1.8"/></svg>')

SNOO = ('<svg aria-hidden="true" viewBox="0 0 32 32" fill="#fff" stroke="#253942" stroke-width="1.3" '
        'stroke-linejoin="round"><path d="m16 12 2-7 5 1.4" fill="none"/><circle cx="24" cy="7" r="2.2"/>'
        '<circle cx="6.5" cy="16" r="3"/><circle cx="25.5" cy="16" r="3"/>'
        '<ellipse cx="16" cy="18" rx="10.4" ry="7.4"/><g fill="#ff4500" stroke="none">'
        '<circle cx="12" cy="17" r="1.65"/><circle cx="20" cy="17" r="1.65"/></g>'
        '<path d="M12 21q4 3 8 0" fill="none" stroke-linecap="round"/></svg>')


def icon(name):
    if name.startswith("x-"):
        key = name.removeprefix("x-")
        return f'<svg aria-label="{key}" viewBox="0 0 24 24" fill="currentColor"><path d="{X_PATHS[key]}"/></svg>'
    return (f'<svg aria-label="{name}" viewBox="0 0 24 24" fill="none" stroke="currentColor" '
            f'stroke-width="1.85" stroke-linecap="round" stroke-linejoin="round"><path d="{PATHS[name]}"/></svg>')


BADGE = ('<svg class="badge" aria-label="Verified" viewBox="0 0 24 24"><path fill="currentColor" fill-rule="evenodd" '
         'd="M12 1.75c1.4 0 2.62.87 3.34 2.19 1.44-.43 2.92-.17 3.91.81s1.24 2.47.81 3.91c1.32.72 2.2 1.94 '
         '2.2 3.34s-.88 2.62-2.2 3.34c.43 1.44.18 2.92-.81 3.9-.99 1-2.47 1.25-3.91.82-.72 1.32-1.94 '
         '2.19-3.34 2.19s-2.62-.87-3.34-2.2c-1.44.44-2.92.18-3.9-.8-1-.99-1.24-2.47-.82-3.91-1.32-.72'
         '-2.19-1.95-2.19-3.34 0-1.4.87-2.62 2.2-3.34-.43-1.44-.18-2.92.8-3.9.99-1 2.47-1.25 3.91-.82'
         '.72-1.32 1.95-2.19 3.34-2.19M10.45 13.3l-2.23-2.25-1.42 1.4 3.7 3.75 6.24-6.77-1.47-1.36z"/></svg>')

CSS = """
* { box-sizing: border-box }
html, body { margin: 0; padding: 0 }
body { --bg:#fff; --fg:#0f1419; --muted:#536471; --line:#eff3f4; background:var(--bg) }
body.dark { --bg:#000; --fg:#e7e9ea; --muted:#71767b; --line:#2f3336 }
main { width:360px; color:var(--fg); font:14px/1.35 Roboto,Arial,"Liberation Sans",
       "Apple Color Emoji","Noto Color Emoji",sans-serif; overflow-wrap:anywhere }
header, .by, .actions, .count, .pill { display:flex; align-items:center }
header { gap:8px }
.identity, .content { flex:1; min-width:0 }
.by { gap:3px; min-width:0 }
.by b, .who { overflow:hidden; text-overflow:ellipsis; white-space:nowrap }
.who, .when { color:var(--muted) }
.when { flex:none; white-space:nowrap }
.avatar { width:32px; height:32px; flex:none; border-radius:50%; display:grid; place-items:center;
          object-fit:cover; background:#c8d2d7; color:#384851; font-size:14px; font-weight:600 }
.x .placeholder { background:#cbd6dc; color:#657786 }
.instagram .placeholder { background:#dbdbdb; color:#999 }
svg { width:18px; height:18px; flex:none }
.badge { width:16px; height:16px; color:#1d9bf0 }
.follow { font-weight:700; white-space:nowrap; line-height:18px }
.text { white-space:pre-wrap }
.count, .pill { gap:4px; white-space:nowrap }
.comment { display:flex; align-items:flex-start }
.x header { padding:11px 12px 0 8px }
.x .avatar { width:45px; height:45px; font-size:18px }
.x .by { font-size:15px }
.x .identity .who { font-size:13px; margin-top:2px }
.x .follow { border-radius:20px; padding:4px 13px; background:var(--fg); color:var(--bg) }
.x svg[aria-label="More"] { width:16px; height:16px; color:var(--muted); opacity:.65 }
.x .post-text { margin:8px 8px 0; font-size:17px; line-height:1.2 }
.stamp { color:var(--muted); font-size:14px; line-height:18px; margin:13px 8px 0 }
.stamp b { color:var(--fg) }
.x .actions { justify-content:space-between; color:var(--muted) }
.x main > .actions { padding:0 12px 0 8px; height:56px; font-size:13px }
.x main > .actions .count { flex:1; gap:5px }
.x main > .actions .count:last-child { flex:none }
.x main > .actions svg { width:21px; height:21px }
.reply-sort { display:flex; align-items:center; justify-content:space-between; padding:0 12px;
              height:48px; border-top:1px solid var(--line); color:var(--muted); font-weight:600 }
.reply-sort span { display:flex; align-items:center; gap:5px }
.reply-sort svg { height:14px; width:14px }
.x .comment { gap:8px; padding:12px 12px 9px 8px }
.x .comment + .comment { border-top:1px solid var(--line) }
.x .comment .by { line-height:18px }
.x .comment .who, .x .comment .when { font-size:13px }
.x .comment .by b { flex-shrink:0; max-width:58% }
.x .tools { display:flex; align-items:center; gap:12px; margin-left:auto; padding-left:4px; color:var(--muted) }
.x .tools svg { width:15px; height:15px }
.x .comment .text { margin-top:2px; font-size:15px; line-height:1.26 }
.x .comment .actions { margin-top:12px; height:22px; font-size:12px }
.x .comment .actions svg { width:15px; height:15px }
.x .comment .count { gap:3px }

.instagram { --fg:#101010; --muted:#737373; --line:#e9e9e9; --soft:#efefef; --sheet:#fff }
.instagram.dark { --fg:#f5f5f5; --muted:#a8a8a8; --line:#292b30; --soft:#26282c; --sheet:#000 }
.instagram header { padding:9px 12px }
.instagram .badge { width:14px; height:14px; color:#0095f6;
                   background:radial-gradient(circle, white 48%, transparent 50%) }
.instagram .follow { border-radius:8px; padding:4px 15px; background:var(--soft); font-size:13px }
.instagram header svg[aria-label="More"] { width:18px }
.instagram .photo { display:block; width:100%; min-height:189px; max-height:480px; object-fit:cover }
.ig-card { min-height:205px; display:grid; align-content:center; padding:26px;
           background:#f5f1e8; color:#292724; font:500 25px/1.2 Georgia,serif; letter-spacing:-.45px }
.ig-actions { display:flex; align-items:center; gap:12px; padding:11px 12px 8px; font-size:13px; font-weight:600 }
.ig-actions svg { width:23px; height:23px; stroke-width:2 }
.ig-actions > svg:last-child { margin-left:auto }
.ig-details { padding:0 12px 10px }
.ig-details .when { font-size:12px }
.ig-details .text { margin-bottom:4px }
.ig-sheet { margin:0; padding:8px 0 11px; border-top:1px solid var(--line); border-radius:14px 14px 0 0;
            background:var(--sheet); text-align:center; font-size:15px }
.ig-sheet::before { content:""; display:block; width:34px; height:4px; background:var(--muted);
                    border-radius:4px; margin:0 auto 10px }
.instagram .comment { padding:11px 12px; gap:10px; background:var(--sheet) }
.instagram .comment .by { gap:5px; font-size:13px }
.instagram .comment .when, .ig-foot, .ig-like { font-size:12px; color:var(--muted) }
.instagram .comment .text { margin-top:3px }
.ig-foot { margin-top:5px; font-weight:600 }
.ig-like { align-self:center; display:grid; justify-items:center; gap:3px; min-width:27px }
.ig-like svg { width:15px; height:15px }

.reddit { --fg:#0f1a1c; --muted:#576f76; --line:#dbe1e3; --soft:#f2f4f5; --join:#0045ac }
.reddit.dark { --bg:#0e1113; --fg:#f2f4f5; --body-text:#d7dadc; --muted:#9cabae; --line:#2a3437;
               --soft:#1a282d; --join:#115bca }
.reddit header { padding:12px 16px 0 }
.reddit .head { width:30px; height:30px; background:#397ca8; color:white }
.reddit .head svg { width:23px; height:23px }
.reddit .by { font-size:13px }
.reddit .when, .reddit .who { font-size:12px }
.reddit .follow { background:var(--join); color:white; border-radius:20px; padding:5px 13px; font-size:12px }
.reddit svg[aria-label="More"] { color:var(--muted); width:16px }
.reddit h2 { margin:12px 16px 0; font-size:19px; line-height:1.23; letter-spacing:-.25px }
.reddit .post-text { padding:10px 16px 12px; font-size:15px; line-height:1.4 }
.reddit .text { color:var(--body-text,var(--fg)) }
.reddit main > .actions { padding:0 16px 12px; gap:7px }
.pill { border-radius:18px; border:1px solid var(--line); background:var(--soft); padding:0 9px; height:32px;
        font-size:12px; font-weight:600; gap:6px }
.pill:last-child { margin-left:auto }
.pill i { width:1px; background:var(--line); height:14px }
.reddit .comment { display:block; padding:10px 16px 8px; border-top:1px solid var(--line) }
.reddit main > .actions + .comment { border-top:6px solid var(--soft) }
.reddit .comment .by { gap:5px }
.reddit .comment .avatar { margin-right:2px; width:26px; height:26px; font-size:11px }
.reddit .comment .text { margin:4px 0 6px }
.reddit .comment .actions { justify-content:flex-end; gap:14px; color:var(--muted); min-height:26px; font-size:12px }
.reddit .comment .count { gap:6px }

.reddit_highlight { --fg:#0f1a1c; --muted:#52636b; --line:#c6cfd3; --soft:#e5ebee;
                    --card:#fef8d6; --card-border:transparent; --thread:#c7c19e }
.reddit_highlight.dark { --bg:#0e1113; --fg:#f2f4f5; --muted:#acb9bf; --line:#465459; --soft:#1a282d;
                         --card:#241f0e; --card-border:#3b3214; --thread:#685d3a; --reply-text:#eceef0 }
.reddit_highlight main { padding:10px 10px 8px }
.reddit_highlight header { gap:6px; font-size:11.5px; line-height:1.25 }
.reddit_highlight .by { flex-wrap:wrap; column-gap:4px }
.reddit_highlight .by b, .reddit_highlight .when, .reddit_highlight .who { white-space:normal }
.reddit_highlight .when { flex:0 1 auto }
.reddit_highlight .avatar { width:28px; height:28px; background:#b9dba3 }
.reddit_highlight header .avatar { width:26px; height:26px; background:#b5e0f6 }
.reddit_highlight .avatar svg { width:88%; height:88% }
.reddit_highlight svg[aria-label="More"] { transform:rotate(90deg); width:16px; height:16px }
.reddit_highlight h2 { margin:9px 0 0; font-size:20px; letter-spacing:-.3px; line-height:1.25 }
.reddit_highlight .post-text { margin-top:6px; font-size:14px; line-height:1.4 }
.reddit_highlight main > .actions { margin:14px 0 6px; gap:7px }
.reddit_highlight .pill { border:0; height:25px; padding:0 9px; gap:5px; font-size:11.5px }
.reddit_highlight .pill:last-child { margin-left:0 }
.reddit_highlight .pill svg { width:14px; height:14px }
.conversation, .comment-search { border:1px solid var(--line); border-radius:20px; color:var(--muted) }
.conversation { padding:7px 12px; font-size:12px }
.discussion-tools { display:flex; align-items:center; gap:10px; margin:7px 0 0; font-size:11px; color:var(--muted) }
.discussion-tools span { display:flex; align-items:center; gap:4px }
.discussion-tools svg { width:12px; height:12px }
.discussion-tools .comment-search { padding:5px 12px; gap:6px }
.highlight-card { margin:9px -4px 0; padding:7px 6px 5px; border-radius:14px; background:var(--card);
                  border:1px solid var(--card-border); color:var(--reply-text,var(--fg)) }
.highlight-reply, .reply-core { position:relative }
.highlight-reply .by { min-height:28px; padding-left:34px; font-size:12px }
.highlight-reply .avatar { position:absolute; left:0; top:0 }
.highlight-reply .text { margin:3px 0 5px 34px; white-space:pre-line; font-size:14px; line-height:1.42 }
.highlight-reply .actions { height:24px; gap:12px; color:var(--muted); font-size:11.5px; font-weight:600 }
.highlight-reply .actions svg { width:14px; height:14px }
.highlight-reply .actions .count { gap:5px }
.highlight-reply svg[aria-label="up"] { color:#ff4500; fill:currentColor }
.highlight-reply svg[aria-label="collapse"] { position:relative; z-index:1; margin:0 -5px 0 7px;
                                            background:var(--card); border-radius:50% }
.reply-core::before, .highlight-reply > .highlight-reply::before { content:""; position:absolute;
                                                                  left:14px; border-left:1px solid var(--thread) }
.reply-core::before { top:28px; bottom:12px }
.highlight-reply > .highlight-reply { margin:6px 0 0 34px }
/* From the parent's collapse control to the center of the child avatar. */
.highlight-reply > .highlight-reply::before { left:-20px; top:-18px; height:32px; width:20px;
                                             box-sizing:border-box; border-bottom:1px solid var(--thread);
                                             border-bottom-left-radius:10px }
.highlight-reply > .highlight-reply .avatar { background:#d5c7ee }
"""


def shorthand(value):
    for divisor, unit in ((10**9, "B"), (10**6, "M"), (1000, "K")):
        if value >= divisor or (divisor > 1000 and value >= divisor * 0.99995):
            return f"{value / divisor:.1f}".rstrip("0").rstrip(".") + unit
    return str(value)


def _image(path, size):
    with Image.open(path) as img:
        img = ImageOps.exif_transpose(img).convert("RGBA")
        img.thumbnail(size, Image.Resampling.LANCZOS)
        buf = BytesIO()
        img.save(buf, format="PNG")
    return "data:image/png;base64," + b64encode(buf.getvalue()).decode("ascii")


def avatar(person, assets, head=False, *, platform="x"):
    cls = "avatar head" if head else "avatar"
    if person["avatar"]:
        src = _image(assets / person["avatar"], (180, 180))
        return f'<img class="{cls}" src="{src}" alt="">'
    if platform == "reddit_highlight":
        return f'<span class="{cls}">{SNOO}</span>'
    if platform == "reddit":
        return f'<span class="{cls}">{escape(person["display_name"][:1].upper())}</span>'
    if platform == "x":
        silhouette = ('<path d="M12 5.3c3 0 4.5 2.4 4.5 5.9 0 3.1-1 4-4.5 4s-4.5-1-4.5-4'
                      'c0-3.5 1.5-5.9 4.5-5.9ZM4 25a8 8 0 0 1 16 0Z"/>')
    else:
        silhouette = '<circle cx="12" cy="9" r="4.4"/><ellipse cx="12" cy="23" rx="8.2" ry="8"/>'
    return f'<svg class="{cls} placeholder" viewBox="0 0 24 24" fill="currentColor">{silhouette}</svg>'


def count(name, n=None):
    return f'<span class="count">{icon(name)}{shorthand(n) if n is not None else ""}</span>'


def x_actions(metrics, slot):
    if slot == "post":
        actions = [("x-reply", metrics["post_comments"]), ("x-repost", metrics["post_reposts"]),
                   ("x-heart", metrics["post_likes"]), ("x-bookmark", metrics["post_bookmarks"])]
    else:
        likes = metrics[slot + "_likes"]
        views = max(likes, min(metrics["post_views"], likes * 8))
        actions = [("x-reply", metrics[slot + "_replies"]), ("x-repost", likes // 17),
                   ("x-heart", likes), ("x-views", views), ("x-bookmark", None)]
    actions.append(("share", None))
    return '<div class="actions">' + "".join(count(name, value) for name, value in actions) + '</div>'


def _post(m, assets):
    person = m["accounts"]["post"]
    name, handle = escape(person["display_name"]), escape(person["handle"])
    badge = BADGE if person["verified"] else ""
    text, stamp = escape(m["post"]), escape(m["times"]["post_time"])
    metrics = m["metrics"]
    follow = '<span class="follow">Follow</span>'
    if m["platform"] == "x":
        return (f'<header>{avatar(person, assets, head=True)}<div class="identity"><div class="by"><b>{name}</b>{badge}</div>'
                f'<div class="who">@{handle}</div></div>{follow}{MORE}</header><div class="text post-text">{text}</div>'
                f'<div class="stamp">{stamp} · <b>{shorthand(metrics["post_views"])}</b> Views</div>'
                + x_actions(metrics, "post"))
    if m["platform"] == "instagram":
        body = f'<div class="text ig-card">{text}</div>'
        caption = ""
        if m["post_image"]:
            src = _image(assets / "images" / m["post_image"], (1080, 1440))
            body = f'<img class="photo" src="{src}" alt="">'
            caption = f'<div class="text"><b>{handle}</b> {text}</div>'
        actions = (count("heart", metrics["post_likes"]) + count("ig-comment", metrics["post_comments"])
                   + count("ig-repost", metrics["post_reposts"]) + icon("plane") + icon("bookmark"))
        relative = re.fullmatch(r"([0-9]+)([mhd])", stamp)
        if relative:
            amount, unit = relative.groups()
            unit = {"m": "minute", "h": "hour", "d": "day"}[unit]
            stamp = f'{amount} {unit}{"s" if amount != "1" else ""} ago'
        return (f'<header>{avatar(person, assets, head=True, platform="instagram")}<div class="by identity">'
                f'<b>{handle}</b>{badge}</div>'
                f'{follow}{MORE}</header>{body}<div class="ig-actions">{actions}</div>'
                f'<div class="ig-details">{caption}<div class="when">{stamp}</div></div>')
    sub = escape(m["subreddit"])
    title = f'<h2>{escape(m["post_title"])}</h2>' if m["post_title"] else ""
    return (f'<header><span class="avatar head">{icon("planet")}</span><div class="identity"><div class="by">'
            f'<b>r/{sub}</b><span class="when">• {stamp}</span></div><div class="who">u/{handle}</div>'
            f'</div><span class="follow">Join</span>{MORE}</header>{title}<div class="text post-text">{text}</div>'
            f'<div class="actions"><span class="pill">{icon("up")}{shorthand(metrics["post_likes"])}'
            f'<i></i>{icon("down")}</span><span class="pill">{icon("reddit-comment")}{shorthand(metrics["post_comments"])}'
            f'</span><span class="pill">{icon("forward")}Share</span></div>')


def _comment(m, slot, assets):
    person = m["accounts"][slot]
    handle, name = escape(person["handle"]), escape(person["display_name"])
    time = escape(m["times"][slot + "_time"])
    badge = BADGE if person["verified"] else ""
    photo = avatar(person, assets, platform=m["platform"])
    text = f'<div class="text">{escape(m[slot])}</div>'
    likes = shorthand(m["metrics"][slot + "_likes"])
    if m["platform"] == "reddit":
        return (f'<section class="comment"><div class="by">{photo}<b>u/{handle}</b><span class="when">• {time}</span>'
                f'</div>{text}<div class="actions">{MORE}<span class="count">{icon("back")} Reply</span>'
                f'<span class="count">{icon("up")}{likes}{icon("down")}</span></div></section>')
    if m["platform"] == "x":
        by = (f'<b>{name}</b>{badge}<span class="who">@{handle}</span><span class="when">· {time}</span>'
              f'<span class="tools">{icon("x-grok")}{MORE}</span>')
        actions = x_actions(m["metrics"], slot)
        side = ""
    else:
        by = f'<b>{handle}</b>{badge}<span class="when">{time}</span>'
        actions = '<div class="ig-foot">Reply</div>'
        side = f'<span class="ig-like">{icon("heart")}{likes}</span>'
    return (f'<section class="comment">{photo}<div class="content"><div class="by">{by}</div>'
            f'{text}{actions}</div>{side}</section>')


def _fragment(meta, assets):
    if meta["platform"] == "reddit_highlight":
        return _highlight_fragment(meta, assets)
    post = _post(meta, assets)
    replies = "".join(_comment(meta, s, assets) for s in ("comment1", "comment2") if s in meta)
    if not replies:
        return post
    if meta["platform"] == "x":
        post += (f'<div class="reply-sort"><span>Most relevant replies{icon("chevron-down")}</span>'
                 f'<span>View quotes{icon("chevron-right")}</span></div>')
    elif meta["platform"] == "instagram":
        post += '<h2 class="ig-sheet">Comments</h2>'
    return post + replies


def _highlight_fragment(m, assets):
    title = m["post_title"].strip()
    headline = escape(title or m["post"])
    body = f'<div class="text post-text">{escape(m["post"])}</div>' if title else ""
    handle = escape(m["accounts"]["post"]["handle"])
    sub, stamp = escape(m["subreddit"]), escape(m["times"]["post_time"])
    metrics = m["metrics"]
    post = (f'<header><span class="avatar">{SNOO}</span><div class="identity"><div class="by">'
            f'<b>r/{sub}</b><span class="when">• {stamp}</span></div><div class="who">u/{handle}</div>'
            f'</div>{MORE}</header><h2 class="text">{headline}</h2>{body}'
            f'<div class="actions"><span class="pill">{icon("up")}{shorthand(metrics["post_likes"])}{icon("down")}</span>'
            f'<span class="pill">{icon("reddit-comment")}{shorthand(metrics["post_comments"])}</span>'
            f'<span class="pill">{icon("award")}</span><span class="pill">{icon("forward")}Share</span></div>'
            '<div class="conversation">Join the conversation</div><div class="discussion-tools">'
            f'<span>Sort by: <b>Best</b>{icon("chevron-down")}</span>'
            f'<span class="comment-search">{icon("search")}Search Comments</span></div>')
    replies = ""
    for slot in ("comment2", "comment1"):
        if slot in m:
            replies = _highlight_reply(m, slot, assets, child=replies)
    return post + (f'<div class="highlight-card">{replies}</div>' if replies else "")


def _highlight_reply(m, slot, assets, child):
    person = m["accounts"][slot]
    photo = avatar(person, assets, platform="reddit_highlight")
    stamp = escape(m["times"][slot + "_time"])
    likes = shorthand(m["metrics"][slot + "_likes"])
    return (f'<section class="highlight-reply"><div class="reply-core"><div class="by">{photo}'
            f'<b>{escape(person["handle"])}</b><span class="when">• {stamp}</span></div>'
            f'<div class="text">{escape(m[slot])}</div><div class="actions">{icon("collapse")}'
            f'<span class="count">{icon("up")}{likes}{icon("down")}</span>'
            f'<span class="count">{icon("reddit-comment")}Reply</span>{MORE}</div></div>{child}</section>')


@contextmanager
def screenshots():
    """Reuse a Chromium page on the thread that created it."""
    with sync_playwright() as pw:
        browser = pw.chromium.launch(args=["--no-sandbox", "--disable-dev-shm-usage"])
        try:
            context = browser.new_context(viewport={"width": 360, "height": 800}, device_scale_factor=3)
            page = context.new_page()

            def capture(meta, assets, destination):
                body = _fragment(meta, assets)
                page.set_content(f'<!doctype html><html lang="en"><meta charset="utf-8"><style>{CSS}</style>'
                                 f'<body class="{meta["platform"]} {meta["theme"]}"><main>{body}</main></body></html>')
                page.locator("main").screenshot(path=str(destination), animations="disabled")

            yield capture
        finally:
            browser.close()


def video_frame(png, orientation, scale):
    width, height = (1080, 1920) if orientation == "portrait" else (1920, 1080)
    frame = Image.new("RGB", (width, height), "black")
    with Image.open(png) as image:
        ratio = min(width / image.width, height / image.height) * scale / 100
        resized = image.convert("RGB").resize((max(1, round(image.width * ratio)),
                                               max(1, round(image.height * ratio))), Image.Resampling.LANCZOS)
        frame.paste(resized, ((width - resized.width) // 2, (height - resized.height) // 2))
    return frame


def audio_timing(path):
    def probe(entries):
        return json.loads(subprocess.check_output(
            ["ffprobe", "-v", "error", "-select_streams", "a:0", "-show_entries", entries, "-of", "json", str(path)],
            stderr=subprocess.PIPE, timeout=config.RENDER_TIMEOUT))

    info = probe("stream=start_time,duration:stream_tags=duration:format=start_time")
    if not info["streams"]:
        raise ValueError(f"No audio stream in {path.name}")
    stream = info["streams"][0]
    start = float(stream.get("start_time", 0))
    offset = max(0.0, start - float(info["format"].get("start_time", 0)))
    timestamp = stream.get("tags", {}).get("DURATION")
    if "duration" in stream:
        length = float(stream["duration"])
    elif timestamp:
        # FFmpeg's Matroska tag is the track's end timestamp.
        hours, minutes, seconds = timestamp.split(":")
        length = int(hours) * 3600 + int(minutes) * 60 + float(seconds) - start
    else:
        # Streaming WebM/Matroska can omit both duration fields. The last
        # audio packet ends independently of the video's last frame.
        packets = probe("packet=pts_time,duration_time")["packets"]
        end = max((float(p["pts_time"]) + float(p.get("duration_time", 0))
                   for p in packets if "pts_time" in p), default=start)
        length = end - start
    if not isfinite(length) or length <= 0:
        raise ValueError(f"Unknown audio duration in {path.name}")
    return offset, length


def encode(frame, destination, meta, options, music=None):
    duration = meta["duration"]
    args = ["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", "-filter_threads", "1",
            "-loop", "1", "-framerate", "30", "-threads", "1", "-i", str(frame)]
    if music:
        start, length = audio_timing(music)
        if meta["match_bgm"]:
            duration = length
        offset = start + meta["offset_fraction"] * max(0, length - duration)
        args.extend(["-vn", "-stream_loop", "-1", "-ss", str(offset), "-i", str(music),
                     "-map", "0:v:0", "-map", "1:a:0"])
        filters = [f"volume={options['volume'] / 100}"]
        if options["fade_in"]:
            filters.append(f"afade=t=in:d={min(duration, options['fade_in'])}")
        if options["fade_out"]:
            fade = min(duration, options["fade_out"])
            filters.append(f"afade=t=out:st={max(0.0, duration - fade)}:d={fade}")
        args.extend(["-af", ",".join(filters), "-c:a", "aac", "-b:a", "192k"])
    args.extend(["-t", str(duration), "-c:v", "libx264", "-tune", "stillimage", "-threads",
                 str(config.FFMPEG_THREADS or 4), "-pix_fmt", "yuv420p", "-movflags", "+faststart", str(destination)])
    result = subprocess.run(args, capture_output=True, text=True, timeout=config.RENDER_TIMEOUT)
    if result.returncode:
        raise RuntimeError(result.stderr.strip())
    return duration
