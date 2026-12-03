"""Prepare the verified post video for the upper Android pane."""
import json
import subprocess

from scrapers import instagram, tiktok


def prepare(code, work):
    source = instagram.InstagramSource(session_key=code)
    url = f"https://www.instagram.com/p/{code}/"
    try:
        response = source.session.get(url, headers=instagram.DOC_HEADERS)
        response.raise_for_status()
        post = page_post(response.text, code)
        if post is None:
            clip, original = source.fetch_one(url, work)
            owner = clip.uploader
        else:
            versions = post.get("video_versions") or []
            if not versions:
                raise ValueError("The post has no video.")
            original = work / "source.mp4"
            owner = post["user"]["username"]
            source._save(versions[0]["url"], original)
    finally:
        source.session.close()
    if not owner:
        raise ValueError("The original video's author could not be verified.")
    duration = tiktok.probe_duration(original)
    if not duration:
        raise ValueError("Could not read the source video duration.")
    graph = ("[0:v]split[bg][fg];[bg]scale=392:522:force_original_aspect_ratio=increase,"
             "crop=392:522,gblur=sigma=16[back];"
             "[fg]scale=392:522:force_original_aspect_ratio=decrease:force_divisible_by=2[front];"
             "[back][front]overlay=(W-w)/2:(H-h)/2,setsar=1,format=yuv420p")
    ffmpeg("-i", str(original), "-filter_complex_threads", "2", "-filter_complex", graph,
           "-an", "-c:v", "libx264", "-preset", "veryfast", "-crf", "17", str(work / "clip.mp4"))
    return original, owner, duration


def page_post(html, code):
    pk = instagram.shortcode_to_pk(code)
    for match in instagram.SJS_RE.finditer(html):
        if '"xig_polaris_media"' not in match[1]:
            continue
        stack = [json.loads(match[1])]
        while stack:
            node = stack.pop()
            if isinstance(node, list):
                stack.extend(node)
            elif isinstance(node, dict):
                media = node.get("xig_polaris_media") or {}
                post = media.get("if_not_gated_logged_out") or {}
                if media.get("code") == post.get("code") == code and str(post.get("pk")) == pk:
                    return post
                stack.extend(node.values())
    return None


def ffmpeg(*args):
    result = subprocess.run([tiktok.find_ffmpeg(), "-nostdin", "-v", "error", *args],
                            capture_output=True, text=True)
    if result.returncode:
        raise RuntimeError(f"FFmpeg: {result.stderr[-500:]}")
    return result.stdout
