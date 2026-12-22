"""Parameter schema, seeded sampling and FFmpeg rendering for Video Transform."""
from __future__ import annotations

from bisect import bisect_right
from dataclasses import dataclass
from fractions import Fraction
from pathlib import Path
from datetime import time
import math
import random
import re
import subprocess

import config
from video_generator import (
    SPLIT_AUDIO_MAX_CHUNKS, SPLIT_AUDIO_MAX_SPREAD, _atempo_chain,
    find_ffmpeg, split_audio_tempos,
)


@dataclass(frozen=True)
class Number:
    low: float
    high: float
    default: float
    step: float


NUMBERS = {
    **{f"Crop_{edge}": Number(0., 60., 0., .1) for edge in ("Top", "Bottom", "Left", "Right")},
    "Zoom": Number(100., 200., 100., .1),
    "Crop_Offset_X": Number(-100., 100., 0., .1), "Crop_Offset_Y": Number(-100., 100., 0., .1),
    "Mirror_Prob": Number(0, 100, 50, 1),
    "Audio_Volume": Number(0, 200, 100, 1), "BGM_Volume": Number(0, 100, 30, 1),
    "Audio_Pitch": Number(-6., 6., 0., .1),
    "Split_Audio_Chunks": Number(2, SPLIT_AUDIO_MAX_CHUNKS, 4, 1),
    "Split_Audio_Spread": Number(0., SPLIT_AUDIO_MAX_SPREAD, .1, .01),
    "Brightness": Number(-.5, .5, 0., .01), "Contrast": Number(.5, 2., 1., .01),
    "Saturation": Number(0., 2.5, 1., .01), "Gamma": Number(.5, 2., 1., .01),
    "Hue": Number(-180., 180., 0., .1), "Warmth": Number(-1., 1., 0., .01),
    "Sharpness": Number(-1., 2., 0., .01), "Vignette": Number(0., 1., 0., .01),
    "Noise": Number(0, 40, 0, 1), "Speed": Number(.5, 2., 1., .01),
    "Trim_Start": Number(0., 600., 0., .1), "Trim_End": Number(0., 600., 0., .1),
}
STYLES = {
    "none": "", "warm": "colorbalance=rm=.08:bm=-.06",
    "cool": "colorbalance=rm=-.06:bm=.08", "vivid": "eq=saturation=1.25:contrast=1.08",
    "vintage": "eq=saturation=.72:contrast=.94,colorbalance=rm=.08:bs=-.08",
    "film": "eq=contrast=1.07:saturation=.88,noise=alls=5:allf=t+u",
    "cinematic": "colorbalance=bs=.09:rh=.09,eq=contrast=1.12:saturation=.9",
    "bw": "hue=s=0",
}
CHOICES = {
    "Crop_Offset_Mode": ("center", "custom", "random"),
    "Mirror": ("none", "horizontal", "vertical", "both", "random_h"),
    "Output_Aspect": ("original", "9:16"), "Audio_Mode": ("keep", "mute", "replace_bgm", "mix_bgm"),
    "Filter_Preset": tuple(STYLES), "Output_FPS": ("original", "30"),
}
FLAGS = {"Strip_Metadata": True, "Split_Audio": False}
DECIMAL = r"[+-]?(?:\d+(?:\.\d+)?|\.\d+)"
RANGE = re.compile(rf"({DECIMAL})\s*(?:~|\.\.)\s*({DECIMAL})")
POSITIVE_RANGE = re.compile(r"(\d+(?:\.\d+)?)\s*-\s*(\d+(?:\.\d+)?)")


def defaults() -> dict:
    return {**{k: [s.default, s.default] for k, s in NUMBERS.items()},
            **{k: [v[0]] for k, v in CHOICES.items()}, **FLAGS, "BGM_Track": ""}


def parse_value(key: str, value):
    """Convert one nonblank cell to the same representation used by the UI."""
    # Excel stores a typed aspect ratio such as 9:16 as a time in General cells.
    if key == "Output_Aspect" and isinstance(value, time):
        value = f"{value.hour}:{value.minute:02d}"
    text = str(value).strip()
    if key in NUMBERS:
        spec = NUMBERS[key]
        match = RANGE.fullmatch(text) or POSITIVE_RANGE.fullmatch(text)
        if not match and not re.fullmatch(DECIMAL, text):
            raise ValueError("Expected a number or range.")
        lo, hi = map(float, match.groups() if match else (text, text))
        if not spec.low <= lo <= hi <= spec.high:
            raise ValueError(f"{spec.low:g} ≤ min ≤ max ≤ {spec.high:g}")
        if isinstance(spec.step, int):
            if not (lo.is_integer() and hi.is_integer()):
                raise ValueError("Expected whole numbers.")
            return [int(lo), int(hi)]
        return [lo, hi]
    if key in CHOICES:
        options = CHOICES[key]
        if text.lower() == "random" and "random" not in options:
            return list(options)
        values = [v.strip().lower() for v in text.split(",")]
        if any(v not in options for v in values):
            raise ValueError(", ".join(options))
        return values
    if key in FLAGS:
        values = {"yes": True, "true": True, "1": True, "no": False, "false": False, "0": False}
        if text.lower() not in values:
            raise ValueError("Expected true/false, yes/no or 1/0.")
        return values[text.lower()]
    if key == "BGM_Track":
        return text
    raise ValueError(key)


def validate_crop(settings: dict) -> None:
    for a, b in (("Crop_Top", "Crop_Bottom"), ("Crop_Left", "Crop_Right")):
        if settings[a][1] + settings[b][1] >= 80:
            raise ValueError(f"{a} + {b} < 80%")


def sample(settings: dict, seed: int) -> dict:
    rng = random.Random(seed)
    p = dict(settings, Seed=seed)
    for k, spec in NUMBERS.items():
        lo, hi = settings[k]
        p[k] = rng.randint(lo, hi) if isinstance(spec.step, int) else rng.uniform(lo, hi)
    for k in CHOICES:
        p[k] = rng.choice(settings[k])
    if p["Mirror"] == "random_h":
        p["Mirror"] = "horizontal" if rng.random() < p["Mirror_Prob"] / 100 else "none"
    if p["Crop_Offset_Mode"] == "random":
        p["Crop_Offset_X"], p["Crop_Offset_Y"] = (rng.uniform(-100, 100) for _ in range(2))
    elif p["Crop_Offset_Mode"] == "center":
        p["Crop_Offset_X"] = p["Crop_Offset_Y"] = 0
    p["Chunk_Tempos"] = (split_audio_tempos(p["Split_Audio_Chunks"], p["Split_Audio_Spread"], rng)
                         if p["Split_Audio"] else [])
    return p


@dataclass(frozen=True)
class Media:
    width: int
    height: int
    sar: float
    fps: float
    duration: float
    audio: bool
    frame_times: tuple[float, ...]

    def frame_at(self, seconds: float) -> float:
        index = max(0, bisect_right(self.frame_times, seconds) - 1)
        # Input seeks round to microseconds. Rounding upward skips this frame.
        return max(0., math.floor(self.frame_times[index] * 1e6) / 1e6)


def probe(path: Path) -> Media:
    ffmpeg = find_ffmpeg()
    # The framehash header describes the decoded picture after autorotation and
    # gives the rational frame time base, including 1001-based NTSC rates.
    proc = subprocess.run([ffmpeg, "-hide_banner", "-threads", str(config.FFMPEG_DECODE_THREADS),
                           "-i", str(path), "-map", "0:V:0",
                           "-frames:v", "1", "-f", "framehash", "-"], capture_output=True, timeout=60)
    if proc.returncode:
        raise ValueError(f"Unreadable video: {path.name}")
    header = proc.stdout.decode("ascii", "replace")
    size = re.search(r"#dimensions 0: (\d+)x(\d+)", header)
    tb = re.search(r"#tb 0: (\d+/\d+)", header)
    ratio = re.search(r"#sar 0: (\d+)/(\d+)", header)
    if not size or not tb:
        raise ValueError(f"Unreadable video: {path.name}")
    fps = float(1 / Fraction(tb[1]))
    sar = int(ratio[1]) / int(ratio[2]) if ratio and int(ratio[2]) else 1
    # Packet presentation times account for VFR gaps and long final frames.
    # Stream-copy scans the video without decoding it or counting audio tails.
    packets = subprocess.run([ffmpeg, "-v", "error", "-i", str(path), "-map", "0:V:0",
                              "-c", "copy", "-f", "framecrc", "-"], capture_output=True, timeout=120)
    clock = re.search(rb"#tb 0: (\d+/\d+)", packets.stdout)
    stamps = sorted((int(pts), int(length)) for pts, length in re.findall(
        rb"^0,\s*-?\d+,\s*(-?\d+),\s*(\d+),", packets.stdout, re.MULTILINE))
    if packets.returncode or not clock or not stamps:
        raise ValueError(f"Unreadable video: {path.name}")
    tick = float(Fraction(clock[1].decode()))
    times = tuple(pts * tick for pts, _ in stamps)
    duration = times[-1] + (stamps[-1][1] * tick or 1 / fps)
    audio = bool(re.search(rb"Stream #0:\d+[^\n]*?: Audio:", proc.stderr))
    return Media(int(size[1]), int(size[2]), sar or 1, fps, duration, audio, times)


def timeline(media: Media, p: dict) -> tuple[float, float]:
    available = max(0., media.duration - .5)
    start = min(p["Trim_Start"], available)
    end = media.duration - min(p["Trim_End"], available - start)
    return start, end


def dimensions(media: Media, p: dict) -> tuple[int, int]:
    if p["Output_Aspect"] == "9:16":
        return 1080, 1920
    return max(2, media.width // 2 * 2), max(2, media.height // 2 * 2)


def picture(media: Media, p: dict) -> str:
    """Edge crop, then cover crop within the remaining pan margin, then scale."""
    w, h = dimensions(media, p)
    width = media.width * (1 - (p["Crop_Left"] + p["Crop_Right"]) / 100)
    height = media.height * (1 - (p["Crop_Top"] + p["Crop_Bottom"]) / 100)
    sar = media.sar if p["Output_Aspect"] == "original" else 1
    aspect = w * sar / (h * media.sar)
    zoom = p["Zoom"] / 100
    cw = min(media.width, max(2, 2 * int(min(width, height * aspect) / zoom / 2)))
    ch = min(media.height, max(2, 2 * int(min(height, width / aspect) / zoom / 2)))
    x = media.width * p["Crop_Left"] / 100 + (width - cw) * (1 + p["Crop_Offset_X"] / 100) / 2
    y = media.height * p["Crop_Top"] / 100 + (height - ch) * (1 + p["Crop_Offset_Y"] / 100) / 2
    filters = [f"crop={cw}:{ch}:{int(x)}:{int(y)}:exact=1", f"scale={w}:{h}", f"setsar={sar}"]
    if p["Mirror"] in ("both", "horizontal"):
        filters.append("hflip")
    if p["Mirror"] in ("both", "vertical"):
        filters.append("vflip")
    filters.extend([STYLES[p["Filter_Preset"]],
                    "eq=brightness={Brightness}:contrast={Contrast}:saturation={Saturation}:gamma={Gamma}".format(**p)])
    if p["Hue"]:
        filters.append(f"hue=h={p['Hue']}")
    if p["Warmth"]:
        shift = .2 * p["Warmth"]
        filters.append(f"colorbalance=rm={shift}:bm={-shift}")
    if p["Sharpness"]:
        filters.append(f"unsharp=5:5:{p['Sharpness']}")
    if p["Vignette"]:
        filters.append(f"vignette=angle={p['Vignette'] * math.pi / 4}")
    if p["Noise"]:
        filters.append(f"noise=alls={p['Noise']}:allf=t+u:all_seed={p['Seed'] % 2147483647}")
    return ",".join(f for f in filters if f)


def _audio_graph(p: dict, duration: float, original: bool, music: bool,
                 audio_input: int, source_offset: float, offset: float, length: float) -> list[str]:
    graph = []
    if original:
        graph.append(f"[{audio_input}:a:0]aresample=48000:async=1:first_pts=0,apad,atrim=start={source_offset}:duration={duration},asetpts=PTS-STARTPTS[raw]")
        stream = "[raw]"
        tempos = p["Chunk_Tempos"]
        if tempos:
            n = len(tempos)
            graph.append(stream + f"asplit={n}" + "".join(f"[s{i}]" for i in range(n)))
            for i, tempo in enumerate(tempos):
                # atempo needs lookahead even when a short chunk ends mid-window.
                warped_duration = duration / n / tempo
                graph.append(f"[s{i}]atrim={duration*i/n}:{duration*(i+1)/n},asetpts=PTS-STARTPTS"
                             + ",apad=pad_dur=0.1" + _atempo_chain(tempo)
                             + f",atrim=duration={warped_duration}[c{i}]")
            graph.append("".join(f"[c{i}]" for i in range(n)) + f"concat=n={n}:v=0:a=1[warped]")
            stream = "[warped]"
        factor = 2 ** (p["Audio_Pitch"] / 12)
        graph.append(stream + f"asetrate={round(48000 * factor)},aresample=48000,apad=pad_dur=0.1"
                     + _atempo_chain(p["Speed"] / factor) + f",volume={p['Audio_Volume']/100}[voice]")
    if music:
        volume = p["BGM_Volume"] / 100
        graph.append(f"[{audio_input + 1}:a:0]asetpts=PTS-STARTPTS,volume={volume}[music]")
    if original and music:
        stream = "[voice][music]amix=inputs=2:duration=longest:normalize=0,"
    else:
        stream = "[voice]" if original else "[music]"
    graph.append(stream + f"apad,atrim=start={offset}:duration={length},asetpts=PTS-STARTPTS[a]")
    return graph


def _run(args: list[str]) -> None:
    result = subprocess.run([find_ffmpeg(), "-hide_banner", "-loglevel", "error", "-nostdin",
                             "-abort_on", "empty_output_stream", "-y", *args], capture_output=True, timeout=config.RENDER_TIMEOUT)
    if result.returncode:
        raise ValueError(result.stderr.decode("utf-8", "replace")[-2000:])


def render(source: Path, dest: Path, p: dict, media: Media, music: Path | None = None,
           *, preview_at: float | None = None) -> dict:
    """Render an item, or at most five output seconds around a source timestamp."""
    start, end = timeline(media, p)
    speed = p["Speed"]
    duration = (end - start) / speed
    offset = 0.
    if preview_at is not None:
        offset = min(max(0., (preview_at-start)/speed - 2.5), max(0., duration - 5))
    original = media.audio and p["Audio_Mode"] in ("mix_bgm", "keep")
    bgm = p["Audio_Mode"] in ("mix_bgm", "replace_bgm")
    length = min(5., duration) if preview_at is not None else duration
    picture_start = start + offset * speed
    seek = media.frame_at(picture_start)
    lead = max(0., picture_start - seek)
    decoder = ["-threads", str(config.FFMPEG_DECODE_THREADS)]
    args = ["-ss", str(seek), "-t", str(lead + length * speed), *decoder, "-i", str(source)]
    # A clip can seek directly to the picture. Split-audio boundaries still refer to
    # the full item, so its audio graph starts at the original trim point.
    audio_input = 0
    source_offset = lead
    if preview_at is not None and original:
        args += ["-ss", str(start), "-t", str(end - start), *decoder, "-i", str(source)]
        audio_input = 1
        source_offset = 0.
    if bgm:
        if music is None:
            raise ValueError("Select a music track.")
        args.extend(["-stream_loop", "-1", "-i", str(music)])
    fps = media.fps if p["Output_FPS"] == "original" else 30
    rate = Fraction(fps).limit_denominator(100000)
    # Pad on the output frame clock. On FFmpeg 7.1, padding on AVTB can clone
    # frames at microsecond intervals.
    graph = [f"[0:V:0]settb=AVTB,setpts=max(0\\,PTS-STARTPTS-{lead}/TB)/{speed},"
             f"{picture(media, p)},fps={rate}:round=up,tpad=stop_mode=clone:stop_duration={length},"
             f"trim=duration={length}[v]"]
    if original or bgm:
        graph.extend(_audio_graph(p, end-start, original, bgm, audio_input, source_offset, offset, length))
    args += ["-filter_complex_threads", str(config.TRANSFORM_FILTER_THREADS), "-filter_complex", ";".join(graph), "-map", "[v]"]
    args += ["-map", "[a]", "-c:a", "aac"] if original or bgm else ["-an"]
    if p["Strip_Metadata"]:
        args += ["-map_metadata", "-1", "-map_chapters", "-1"]
    args += ["-t", str(length), "-c:v", "libx264", "-preset", "veryfast", "-pix_fmt", "yuv420p",
             "-threads", str(config.FFMPEG_THREADS or 4), "-movflags", "+faststart"]
    dest.parent.mkdir(parents=True, exist_ok=True)
    pending = dest.with_name(dest.name + ".part")
    try:
        _run([*args, "-f", "mp4", str(pending)])
        pending.replace(dest)
    finally:
        pending.unlink(missing_ok=True)
    w, h = dimensions(media, p)
    return {"Resolution": f"{w}x{h}", "FPS": fps, "Applied_Trim_Start": start,
            "Applied_Trim_End": media.duration - end}


def preview_frames(source: Path, directory: Path, media: Media, p: dict, at: float) -> tuple[bytes, bytes]:
    start, end = timeline(media, p)
    at = media.frame_at(max(start, min(at, math.nextafter(end, start))))
    frames = []
    for name, filters in (("before", []), ("after", ["-vf", picture(media, p)])):
        dest = directory / f"{name}.png"
        _run(["-ss", str(at), "-threads", str(config.FFMPEG_DECODE_THREADS), "-i", str(source),
              "-map", "0:V:0", *filters, "-frames:v", "1", str(dest)])
        frames.append(dest.read_bytes())
    return frames[0], frames[1]
