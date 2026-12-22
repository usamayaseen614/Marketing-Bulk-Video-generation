import csv
import io
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
from threading import Barrier
from zipfile import ZipFile

import imageio_ffmpeg
import pytest
from PIL import Image

import config
from integrations import drive
from jobs import store, worker
from jobs.runners import transform as runner
from transform_assets import Assets
import transform_excel as excel
import transform_presets as presets
import video_transform as vt


@pytest.mark.parametrize("key,raw,want", [
    ("Zoom", "115", [115, 115]), ("Zoom", "105~120", [105, 120]),
    ("Zoom", "105..120", [105, 120]), ("Zoom", "105-120", [105, 120]),
    ("Brightness", "-0.1~0.1", [-.1, .1]), ("Brightness", "-0.05", [-.05, -.05]),
    ("Brightness", "-.2..-.1", [-.2, -.1]), ("Split_Audio", "YES", True),
    ("Strip_Metadata", 0, False), ("Filter_Preset", "Warm,cool", ["warm", "cool"]),
    ("Mirror", "random", list(vt.CHOICES["Mirror"])), ("Crop_Offset_Mode", "random", ["random"]),
])
def test_parse(key, raw, want):
    assert vt.parse_value(key, raw) == want


@pytest.mark.parametrize("key,raw", [("Brightness", "-.1-.1"), ("Zoom", "110..105"),
                                     ("Speed", "nan"), ("Zoom", "99"), ("Mirror", "wrong"),
                                     ("Split_Audio_Chunks", "2.2"), ("Split_Audio", "maybe")])
def test_bad_cell(key, raw):
    with pytest.raises(ValueError):
        vt.parse_value(key, raw)


def test_excel_and_deck():
    paths = ["a/猫.mov", "b/猫.mp4", "b/other.mkv"]
    rows = excel.read_sheet(excel.template(paths), "template.xlsx")
    assert list(rows[0])[:-1] == list(excel.COLUMNS)
    assert [r["Video"] for r in rows] == paths
    csv_data = ("Video,Variants,Output_Name,Zoom,Audio_Mode,BGM_Track\n"
                "A/猫,2,名字,101-120,replace_bgm,Song\n"
                "a/猫.MOV,,名字,,mix_bgm,\nB/猫,2,名字,,mix_bgm,\n"
                "missing,,,,,\n猫,,,,,\nother,,,oops,,\n").encode("utf-8-sig")
    rows = excel.read_sheet(csv_data, "x.csv")
    plan = excel.expand(paths, vt.defaults(), 3, rows, flatten=True, tracks=["song.wav", "t.wav"])
    assert len(plan.warnings) == 3
    assert plan.matched == set(paths)
    assert [t.output for t in plan.tasks] == ["名字_v01.mp4", "名字_v02.mp4", "名字.mp4",
                                              "名字_v01_2.mp4", "名字_v02_2.mp4"]
    items = list(excel.job_items(plan.tasks, "job", ["song.wav", "t.wav"]))
    assert items == list(excel.job_items(plan.tasks, "job", ["song.wav", "t.wav"]))
    assert items[0]["meta"]["params"]["BGM_Track"] == "song.wav"
    assert {i["meta"]["params"]["BGM_Track"] for i in items[2:4]} == {"song.wav", "t.wav"}
    rows.pop()  # the third source is now unlisted
    plan = excel.expand(paths, vt.defaults(), 3, rows, True, tracks=["song.wav"])
    assert plan.tasks[-1].output == "b/other_v03.mp4"
    assert len(plan.tasks) == 8
    assert not excel.expand(paths, vt.defaults(), 3, []).tasks
    with pytest.raises(ValueError, match="Crop_Top"):
        vt.validate_crop(dict(vt.defaults(), Crop_Top=[0, 50], Crop_Bottom=[30, 30]))


@pytest.mark.parametrize("raw", [2, "2", 2.0, "2.0"])
def test_integer_valued_variants(raw):
    row = {"_row": 2, "Video": "promo.mp4", "Variants": raw}
    plan = excel.expand(["promo.mp4"], vt.defaults(), 1, [row])
    assert not plan.warnings
    assert [task.output for task in plan.tasks] == ["promo_v01.mp4", "promo_v02.mp4"]


@pytest.mark.parametrize("raw", [2.5, "2.5", 0, "-1.0", "abc", "NaN", "inf"])
def test_invalid_variant_counts(raw):
    row = {"_row": 2, "Video": "promo.mp4", "Variants": raw}
    plan = excel.expand(["promo.mp4"], vt.defaults(), 1, [row])
    assert not plan.tasks
    assert plan.warnings == [(2, "Variants", str(raw), "Expected a positive integer.")]


def test_explicit_output_names_use_row_variant_numbers():
    data = ("Video,Output_Name,Variants\n"
            "promo,warm_cut,1\npromo,cool_cut,1\npromo,warm_cut,1\n"
            "promo,remix,2\npromo,,1\npromo,,1\n")
    plan = excel.expand(["promo.mp4"], vt.defaults(), 1, excel.read_sheet(data.encode(), "cuts.csv"))
    assert not plan.warnings
    assert [task.output for task in plan.tasks] == [
        "warm_cut.mp4", "cool_cut.mp4", "warm_cut_2.mp4", "remix_v01.mp4", "remix_v02.mp4",
        "promo_v06.mp4", "promo_v07.mp4",
    ]


def test_presets(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "PRESETS_ROOT", tmp_path)
    assert len(presets.records()) >= 3
    s = dict(vt.defaults(), Mirror=["both"], Zoom=[101, 105], Noise=[1.0, 2.0])
    presets.save("我的预设", s, 2)
    record = presets.records()[-1]
    assert record["settings"] == s and record["variants"] == 2
    assert all(type(v) is float for v in record["settings"]["Zoom"])
    assert all(type(v) is int for v in record["settings"]["Noise"])
    with pytest.raises(ValueError):
        presets.save(record["name"], s, 2)
    with pytest.raises(ValueError):
        presets.delete(next(iter(presets.BUILTINS)))
    presets.delete(record["id"])
    assert all(r["builtin"] for r in presets.records())


@pytest.fixture(scope="module")
def inputs(tmp_path_factory):
    root = tmp_path_factory.mktemp("media")
    exe = imageio_ffmpeg.get_ffmpeg_exe()
    def make(name, args):
        subprocess.run([exe, "-loglevel", "error", "-y", *args, str(root/name)], check=True)
    make("source.mp4", ["-f", "lavfi", "-i", "testsrc2=s=96x64:r=24:d=7",
                        "-f", "lavfi", "-i", "sine=frequency=330:duration=7",
                        "-c:v", "libx264", "-c:a", "aac", "-metadata", "title=Original Title"])
    make("silent.mp4", ["-i", str(root/"source.mp4"), "-t", "1", "-an", "-c:v", "copy"])
    make("song.wav", ["-f", "lavfi", "-i", "sine=frequency=600:duration=0.35"])
    return root


@pytest.fixture
def bundled(monkeypatch):
    exe = imageio_ffmpeg.get_ffmpeg_exe()
    monkeypatch.setattr(vt, "find_ffmpeg", lambda: exe)
    return exe


def test_frames_clip_and_filters(inputs, tmp_path, bundled):
    source = inputs / "source.mp4"
    info = vt.probe(source)
    assert (info.width, info.height, info.audio) == (96, 64, True)
    settings = dict(vt.defaults(), Crop_Top=[8, 8], Crop_Bottom=[9, 9], Crop_Left=[5, 5],
                    Crop_Right=[3, 3], Zoom=[108, 120], Crop_Offset_Mode=["custom"],
                    Crop_Offset_X=[-90, -90], Crop_Offset_Y=[80, 80], Mirror=["both"],
                    Audio_Mode=["mix_bgm"], Audio_Pitch=[3., 3.], Split_Audio=True, Speed=[1.1, 1.1],
                    Trim_Start=[.4, .4], Trim_End=[.3, .3], Brightness=[.05, .05],
                    Contrast=[1.1, 1.1], Hue=[15, 15], Warmth=[.5, .5],
                    Sharpness=[-.5, -.5], Vignette=[.3, .3], Noise=[10, 10])
    params = vt.sample(settings, 328)
    for style in vt.STYLES:
        params["Filter_Preset"] = style
        before, after = vt.preview_frames(source, tmp_path, info, params, 1)
        assert before != after and Image.open(io.BytesIO(after)).size == (96, 64)
    graph = vt.picture(info, params)
    assert "hflip,vflip" in graph and "crop=" in graph
    for preview in (True, False):
        out = tmp_path / f"clip-{preview}.mp4"
        vt.render(source, out, params, info, inputs/"song.wav", preview_at=3.5 if preview else None)
        metadata = probe_streams(out)
        video, audio = metadata["streams"]
        assert video["codec_name"] == "h264" and video["pix_fmt"] == "yuv420p"
        assert audio["codec_name"] == "aac" and "title" not in metadata["format"]["tags"]
        expected = 5 if preview else (7-.4-.3)/1.1
        expected_frames = 120 if preview else 137
        assert int(video["nb_frames"]) == expected_frames
        assert float(video["duration"]) == pytest.approx(expected_frames / 24)
        assert float(audio["duration"]) == pytest.approx(expected, abs=.001)


def probe_streams(path):
    ffprobe = shutil.which("ffprobe")
    if not ffprobe:
        pytest.skip("Stream metadata assertions require the ffprobe CLI.")
    return json.loads(subprocess.check_output([ffprobe, "-v", "error", "-show_streams",
                                               "-show_format", "-of", "json", str(path)]))


def test_render_filters_reach_eof_with_looped_music(inputs, tmp_path, bundled, monkeypatch):
    source = inputs / "source.mp4"
    media = vt.probe(source)
    params = dict(vt.sample(vt.defaults(), 0), Audio_Mode="mix_bgm", Trim_Start=1.,
                  Trim_End=4., Speed=.5)
    run = vt._run

    def run_without_output_limit(args):
        graph = args[args.index("-filter_complex") + 1]
        video = graph.split(";")[0]
        assert video.index("fps=24:round=up") < video.index("tpad=") < video.index("trim=duration=4.0[v]")
        # Let the filters signal EOF themselves, including amix with a looping input.
        limit = args.index("-t", args.index("-map"))
        run(args[:limit] + args[limit + 2:])

    monkeypatch.setattr(vt, "_run", run_without_output_limit)
    monkeypatch.setattr(config, "RENDER_TIMEOUT", 15)
    out = tmp_path / "mixed.mp4"
    vt.render(source, out, params, media, inputs / "song.wav")
    video, audio = probe_streams(out)["streams"]
    assert int(video["nb_frames"]) == 96
    assert float(video["duration"]) == float(audio["duration"]) == 4


@pytest.mark.parametrize("name,mode,audio", [("silent", "keep", False), ("source", "mute", False),
                                             ("silent", "mix_bgm", True), ("source", "replace_bgm", True)])
def test_audio_aspect_trim(inputs, tmp_path, bundled, name, mode, audio):
    source = inputs / f"{name}.mp4"
    params = vt.sample(dict(vt.defaults(), Audio_Mode=[mode], Trim_Start=[100., 100.],
                            Trim_End=[50., 50.], Output_Aspect=["9:16"], Output_FPS=["30"],
                            Strip_Metadata=False), 42)
    out = tmp_path / "out.mp4"
    applied = vt.render(source, out, params, vt.probe(source), inputs/"song.wav")
    metadata = probe_streams(out)
    assert len(metadata["streams"]) == (2 if audio else 1)
    assert applied["Resolution"] == "1080x1920"
    stream = metadata["streams"][0]
    assert (stream["width"], stream["height"], stream["r_frame_rate"]) == (1080, 1920, "30/1")
    assert float(stream["duration"]) == pytest.approx(.5, abs=.08)
    if name == "source":
        assert metadata["format"]["tags"]["title"] == "Original Title"


def test_zip_assets(inputs, tmp_path):
    archive = io.BytesIO()
    with ZipFile(archive, "w") as z:
        z.write(inputs/"source.mp4", "素材/clip.mp4")
        z.writestr("../outside.mp4", b"x")
        z.writestr("__MACOSX/._clip.mp4", b"x")
        z.writestr("notes.txt", b"notes")
    pool = Assets.zip(archive)
    assert pool.paths == ["素材/clip.mp4"]
    pool.write(tmp_path, pool.paths)
    assert (tmp_path/pool.paths[0]).read_bytes() == (inputs/"source.mp4").read_bytes()


@pytest.mark.parametrize("mode", ["local", "files", "chunks"])
def test_worker_resume_and_delivery(inputs, tmp_path, monkeypatch, bundled, mode):
    monkeypatch.setattr(config, "JOBS_ROOT", tmp_path/"jobs")
    monkeypatch.setattr(config, "DB_PATH", config.JOBS_ROOT/"jobs.db")
    monkeypatch.setattr(config, "MAIL_TO", [])
    store.init_db()
    jid = store.new_job_id()
    store.make_job_dirs(jid)
    source = "素材/nested/片段.mp4"
    remote = {source: {"id": "v", "size": (inputs/"silent.mp4").stat().st_size}}
    plans = excel.expand([source], vt.defaults(), 3, None, flatten=mode == "chunks")
    store.create_job(store.KIND_TRANSFORM, {"delivery": mode, "chunk_size": 2, "total": 3, "inputs": remote},
                     job_id=jid, items=excel.job_items(plans.tasks, jid, []))
    job = store.claim_next_job()
    def download(id, path, size):
        assert id == "v"
        if not path.exists():
            path.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(inputs/"silent.mp4", path)
    monkeypatch.setattr(drive, "download_file", download)
    monkeypatch.setattr(drive, "ensure_path", lambda parts, parent_id=None: "/".join(parts))
    uploads = {}
    def upload(path, parent, name):
        if mode != "local" and len(uploads) == 1 and not interrupted[0]:
            interrupted[0] = True
            raise KeyboardInterrupt
        assert (parent, name) not in uploads
        uploads[parent, name] = path.read_bytes()
        return {"id": name}
    interrupted = [False]
    monkeypatch.setattr(drive, "upload_verified", upload)
    real_render = runner.render
    def interrupt_second(source, dest, *args):
        if "_v02" in dest.name:
            raise KeyboardInterrupt
        return real_render(source, dest, *args)
    with monkeypatch.context() as first_run:
        first_run.setattr(config, "TRANSFORM_WORKERS", 1)
        first_run.setattr(runner, "render", interrupt_second)
        with pytest.raises(KeyboardInterrupt):
            runner.run(job)
    assert store.item_counts(jid)["rendered"] == 1
    first_path = store.videos_dir(jid) / plans.tasks[0].output
    first_finished = first_path.stat().st_mtime_ns
    runner._render_items(jid, store.pending_render_items(jid), job["params"])
    assert first_path.stat().st_mtime_ns == first_finished
    times = {p: p.stat().st_mtime_ns for p in store.videos_dir(jid).rglob("*.mp4")}
    assert len(times) == 3
    if mode != "local":
        with monkeypatch.context() as interrupted_upload, pytest.raises(KeyboardInterrupt):
            interrupted_upload.setattr(config, "DRIVE_UPLOAD_CONCURRENCY", 1)
            runner.run(job)
        assert store.item_counts(jid)["uploaded"] == (2 if mode == "chunks" else 1)
    assert store.requeue_stale_jobs(stale_seconds=0) == [jid]
    monkeypatch.setattr(config, "JOB_PURGE_ON_FINISH", mode == "files")
    monkeypatch.setattr(config, "UPLOAD_FREE_LOCAL", True)
    worker.run_job(store.claim_next_job())
    final = store.get_job(jid)
    assert final["status"] == store.STATUS_SUCCEEDED, final["error"]
    if mode == "files":
        assert not store.videos_dir(jid).exists()
    else:
        assert all(path.stat().st_mtime_ns == stamp for path, stamp in times.items())
    result = final["result"]
    log = Path(result["log_path"]).read_bytes()
    assert log.startswith(b"\xef\xbb\xbf")
    rows = list(csv.DictReader(io.StringIO(log.decode("utf-8-sig"))))
    assert len(rows) == 3 and len({r["Seed"] for r in rows}) == 3
    assert rows[0]["Video"] == source and rows[0]["Resolution"] == "96x64"
    assert rows[1]["Status"] == "done" and rows[1]["Variant"] == "2"
    assert set(vt.defaults()).issubset(rows[0])
    if mode == "local":
        with ZipFile(result["zip_path"]) as zf:
            assert zf.read("transform_log.csv") == log
            assert zf.namelist()[:-1] == [task.output for task in plans.tasks]
    else:
        assert store.item_counts(jid)["uploaded"] == 3
        assert (f"transform_{jid}", "transform_log.csv") in uploads
        if mode == "chunks":
            archives = [ZipFile(io.BytesIO(data)) for (_, key), data in uploads.items() if key.endswith(".zip")]
            assert [len(z.namelist()) for z in archives] == [2, 1]
            assert all("/" not in name for z in archives for name in z.namelist())
        else:
            assert all(("素材/nested", task.output.split("/")[-1]) in uploads for task in plans.tasks)
    assert jid in store.reap_old_jobs(retention_days=0)
    assert not store.job_dir(jid).exists()
    assert store.get_job(jid)["status"] == store.STATUS_SUCCEEDED


@pytest.mark.parametrize("mode", ["files", "chunks"])
def test_parallel_variants_and_uploads(inputs, tmp_path, monkeypatch, bundled, mode):
    monkeypatch.setattr(config, "JOBS_ROOT", tmp_path)
    monkeypatch.setattr(config, "DB_PATH", tmp_path / "jobs.db")
    monkeypatch.setattr(config, "TRANSFORM_WORKERS", 2)
    monkeypatch.setattr(config, "DRIVE_UPLOAD_CONCURRENCY", 2)
    store.init_db()
    jid = store.new_job_id()
    store.make_job_dirs(jid)
    source = "clips/shared.mp4"
    plan = excel.expand([source], vt.defaults(), 4, None)
    options = dict(delivery=mode, total=4, drive_folder="chosen", chunk_size=2,
                   inputs={source: {"id": "source", "size": 0}})
    store.create_job(store.KIND_TRANSFORM, options, job_id=jid, items=excel.job_items(plan.tasks, jid, []))
    downloads, directories, uploaded = [], [], []
    renders, uploads = Barrier(2, timeout=10), Barrier(2, timeout=10)

    def download(file_id, path, size):
        downloads.append(file_id)
        path.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(inputs / "silent.mp4", path)

    def render(*args):
        renders.wait()
        return vt.render(*args)

    def folder(parts, parent=None):
        directories.append(tuple(parts))
        return "/".join(parts)

    def upload(path, parent, name):
        assert drive._configured_target() == "chosen"
        if name != "transform_log.csv":
            uploads.wait()
            if mode == "files":
                assert parent == "clips" and path.stat().st_size
            else:
                with ZipFile(path) as archive:
                    assert len(archive.namelist()) == 2
        uploaded.append(name)
        return {"id": name}

    monkeypatch.setattr(drive, "download_file", download)
    monkeypatch.setattr(runner, "render", render)
    monkeypatch.setattr(drive, "ensure_path", folder)
    monkeypatch.setattr(drive, "upload_verified", upload)
    result = runner.run(store.claim_next_job())
    assert result["uploaded"] == 4 and not result.get("error")
    assert downloads == ["source"]
    assert directories.count(("clips",)) == (1 if mode == "files" else 0)
    assert uploaded[-1] == "transform_log.csv"
    assert len(set(uploaded)) == len(uploaded) == (5 if mode == "files" else 3)
    assert all(i["render_attempts"] == i["upload_attempts"] == 1 for i in store.list_items(jid))


def test_probe_and_pitch_preserves_sync(inputs, tmp_path, bundled):
    import numpy as np
    source = inputs / "source.mp4"
    params = vt.sample(dict(vt.defaults(), Audio_Pitch=[6., 6.], Split_Audio=True,
                            Speed=[1.5, 1.5], Trim_Start=[1., 1.], Trim_End=[1., 1.]), 165)
    out = tmp_path / "pitch.mp4"
    vt.render(source, out, params, vt.probe(source))
    raw = subprocess.check_output([bundled, "-v", "error", "-i", str(out), "-vn", "-ac", "1",
                                   "-ar", "16000", "-f", "f32le", "-"])
    signal = np.frombuffer(raw, dtype="<f4")
    assert len(signal)/16000 == pytest.approx(5/1.5, abs=.06)
    window = signal[8000:16000]
    frequency = np.argmax(abs(np.fft.rfft(window * np.hanning(len(window))))) * 16000 / len(window)
    assert frequency == pytest.approx(330 * 2**.5, abs=5)


def test_failed_delivery_keeps_zip_and_log(inputs, tmp_path, monkeypatch, bundled):
    monkeypatch.setattr(config, "JOBS_ROOT", tmp_path)
    monkeypatch.setattr(config, "DB_PATH", tmp_path/"test.db")
    monkeypatch.setattr(config, "MAIL_TO", [])
    monkeypatch.setattr(config, "JOB_PURGE_ON_FINISH", True)
    store.init_db()
    jid = store.new_job_id()
    store.make_job_dirs(jid)
    pool = store.assets_dir(jid) / "inputs"
    pool.mkdir()
    shutil.copyfile(inputs/"silent.mp4", pool/"silent.mp4")
    (pool/"bad.mp4").write_bytes(b"broken")
    plan = excel.expand(["bad.mp4", "silent.mp4"], vt.defaults(), 1, None)
    store.create_job(store.KIND_TRANSFORM, {"delivery": "files", "total": 2},
                     job_id=jid, items=excel.job_items(plan.tasks, jid, []))
    monkeypatch.setattr(drive, "ensure_path", lambda *args: "target")
    def upload(path, parent, name):
        if name.endswith(".mp4"):
            raise drive.DriveError("upload failed")
        return {"id": "log"}
    monkeypatch.setattr(drive, "upload_verified", upload)
    worker.run_job(store.claim_next_job())
    final = store.get_job(jid)
    assert final["status"] == store.STATUS_FAILED
    with ZipFile(final["result"]["zip_path"]) as archive:
        assert set(archive.namelist()) == {"silent.mp4", "transform_log.csv"}
        rows = list(csv.DictReader(io.StringIO(archive.read("transform_log.csv").decode("utf-8-sig"))))
    assert rows[0]["Status"] == "failed" and rows[0]["Error"]
    assert store.list_items(jid)[0]["render_attempts"] == config.RENDER_ATTEMPTS
    assert rows[1]["Upload_Status"] == "failed"
    assert store.list_items(jid)[1]["upload_attempts"] == config.DRIVE_UPLOAD_ATTEMPTS
    assert not store.assets_dir(jid).exists()


def test_drive_input_folder_paths(monkeypatch, tmp_path):
    monkeypatch.setattr(drive, "folder_info", lambda id: {"id": id})
    monkeypatch.setattr(drive, "_children", lambda id: [
        dict(id="sub", name="folder", mimeType=drive.FOLDER_MIME),
        dict(id="a", name="file.mp4", mimeType="video/mp4")] if id == "root" else [
        dict(id="b", name="file.mp4", mimeType="video/mp4"),
        dict(id="c", name="song.ogg", mimeType="audio/ogg")])
    inputs = Assets.folder("root", "video")
    music = Assets.folder("root", "audio")
    assert inputs.paths == ["file.mp4", "folder/file.mp4"]
    assert music.paths == ["folder/song.ogg"]
    downloaded = []
    monkeypatch.setattr(drive, "download_file", lambda *args: downloaded.append(args))
    inputs.write(tmp_path, ["folder/file.mp4"])
    assert downloaded == [("b", tmp_path/"folder/file.mp4", 0)]


def test_original_dimensions_rate_and_mirror(tmp_path, bundled):
    import numpy as np
    source = tmp_path/"odd.mov"
    subprocess.run([bundled, "-loglevel", "error", "-f", "lavfi",
                    "-i", "testsrc=s=101x65:r=30000/1001:d=0.3", "-c:v", "libx264",
                    "-pix_fmt", "yuv444p", str(source)], check=True)
    media = vt.probe(source)
    assert (media.width, media.height) == (101, 65)
    assert media.fps == pytest.approx(30000/1001)
    p = vt.sample(dict(vt.defaults(), Trim_Start=[100., 100.], Trim_End=[100., 100.]), 3)
    assert vt.timeline(media, p) == (0., media.duration)
    _, normal = vt.preview_frames(source, tmp_path, media, p, .1)
    p["Mirror"] = "horizontal"
    _, flipped = vt.preview_frames(source, tmp_path, media, p, .1)
    rgb = np.array(Image.open(io.BytesIO(normal)).convert("RGB"), dtype=float)
    mirror = np.array(Image.open(io.BytesIO(flipped)).convert("RGB"), dtype=float)
    assert rgb.shape == (64, 100, 3)
    assert abs(rgb[:, ::-1] - mirror).mean() < 1
    out = tmp_path/"original.mp4"
    vt.render(source, out, p, media)
    assert probe_streams(out)["streams"][0]["r_frame_rate"] == "30000/1001"


def test_template_typed_aspect():
    from datetime import time
    from openpyxl import load_workbook
    book = load_workbook(io.BytesIO(excel.template(["video.mov"])))
    ws = book.active
    ws.cell(2, excel.COLUMNS.index("Output_Aspect")+1, time(9, 16))
    data = io.BytesIO()
    book.save(data)
    plan = excel.expand(["video.mov"], vt.defaults(), 1, excel.read_sheet(data.getvalue(), "params.xlsx"))
    assert not plan.warnings and plan.tasks[0].settings["Output_Aspect"] == ["9:16"]


def test_trim_inside_vfr_gap_with_short_audio_chunks(tmp_path, bundled):
    import numpy as np
    source = tmp_path / "variable.mp4"
    subprocess.run([
        bundled, "-v", "error", "-f", "lavfi", "-i", "testsrc2=s=96x64:r=24:d=2",
        "-f", "lavfi", "-i", "sine=duration=4", "-vf", "select='lt(t,0.3)+gt(t,1.7)'",
        "-fps_mode", "vfr", "-c:v", "libx264", "-c:a", "aac", str(source),
    ], check=True)
    media = vt.probe(source)
    assert media.duration == pytest.approx(2)
    params = vt.sample(dict(vt.defaults(), Trim_Start=[.5, .5], Trim_End=[600., 600.],
                            Speed=[2., 2.], Output_FPS=["30"], Audio_Pitch=[6., 6.],
                            Split_Audio=True, Split_Audio_Chunks=[24, 24]), 100)
    before, after = vt.preview_frames(source, tmp_path, media, params, 1000)
    assert before and after
    for at in (None, 1000):
        out = tmp_path / "trimmed.mp4"
        vt.render(source, out, params, media, preview_at=at)
        video, audio = probe_streams(out)["streams"]
        assert int(video["nb_frames"]) == 8
        assert float(video["duration"]) == pytest.approx(8/30, abs=1e-6)
        assert float(audio["duration"]) == pytest.approx(.25, abs=.025)
        samples = subprocess.check_output([bundled, "-v", "error", "-i", str(out),
                                           "-vn", "-f", "f32le", "-"])
        assert np.sqrt(np.mean(np.frombuffer(samples, dtype="<f4") ** 2)) > .02


@pytest.mark.parametrize("name,mode", [("source", "replace_bgm"), ("silent", "mix_bgm")])
def test_bgm_gain_applies_across_loops(inputs, tmp_path, bundled, name, mode):
    import numpy as np
    source = inputs / f"{name}.mp4"
    media = vt.probe(source)
    levels = []
    for gain in (25, 100):
        p = vt.sample(dict(vt.defaults(), BGM_Volume=[gain, gain], Audio_Mode=[mode]), 3)
        out = tmp_path / "bgm.mp4"
        vt.render(source, out, p, media, inputs / "song.wav")
        samples = subprocess.check_output([bundled, "-v", "error", "-ss", "0.7", "-i", str(out),
                                           "-t", "0.2", "-vn", "-f", "f32le", "-"])
        levels.append(np.sqrt(np.mean(np.frombuffer(samples, dtype="<f4") ** 2)))
    assert levels[0] / levels[1] == pytest.approx(.25, abs=.02)


def test_second_worker_leaves_live_job_running(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "JOBS_ROOT", tmp_path)
    monkeypatch.setattr(config, "PRESETS_ROOT", tmp_path / "_presets")
    monkeypatch.setattr(config, "DB_PATH", tmp_path / "jobs.db")
    store.init_db()
    jid = store.create_job(store.KIND_TRANSFORM)
    assert store.claim_next_job()["id"] == jid
    # main installs process signal handlers, so exercise a second real process.
    env = dict(os.environ, BVG_IGNORE_DOTENV="1", BVG_JOBS_ROOT=str(tmp_path),
               BVG_DB_PATH=str(config.DB_PATH), BVG_PRESETS_ROOT=str(config.PRESETS_ROOT),
               BVG_JOB_STALE_SECONDS="300")
    subprocess.run([sys.executable, "-m", "jobs.worker", "--once"],
                   env=env, capture_output=True, check=True)
    record = store.get_job(jid)
    assert record["status"] == store.STATUS_RUNNING and record["attempts"] == 1


def test_destination_override_beats_default_root(monkeypatch):
    monkeypatch.setattr(config, "DRIVE_ROOT_FOLDER_ID", "default")
    monkeypatch.setattr(drive, "resolve_target", lambda: ("shared", "chosen"))
    drive.set_target("chosen")
    try:
        assert drive.root_folder_id() == "chosen"
    finally:
        drive.set_target(None)
    assert drive.root_folder_id() == "default"


def test_file_and_directory_name_collision(tmp_path):
    data = io.BytesIO()
    with ZipFile(data, "w") as archive:
        archive.writestr("nested.mp4", b"root")
        archive.writestr("nested.mp4/inner.mp4", b"inner")
    pool = Assets.zip(data)
    for _ in range(2):
        pool.write(tmp_path, pool.paths)
        assert (tmp_path / "nested_2.mp4").read_bytes() == b"root"
        assert (tmp_path / "nested.mp4/inner.mp4").read_bytes() == b"inner"


def test_zip_download_offers_whole_archive_when_job_opens(tmp_path, monkeypatch):
    from unittest.mock import patch
    from streamlit.testing.v1 import AppTest
    import ui_common

    archive = tmp_path / "transformed_videos.zip"
    with ZipFile(archive, "w") as zf:
        zf.writestr("input.mp4", bytes(range(256)))

    monkeypatch.setattr(config, "DB_PATH", tmp_path / "jobs.db")
    monkeypatch.setattr(config, "JOBS_ROOT", tmp_path)
    store.init_db()
    for _ in range(2):
        jid = store.create_job(store.KIND_TRANSFORM, label="Batch")
        store.finish_job(jid, store.STATUS_SUCCEEDED, result={"zip_path": str(archive)})

    app = Path(__file__).resolve().parents[1] / "app.py"
    at = AppTest.from_file(str(app)).switch_page("pages/1_Jobs.py").run()
    assert not at.exception
    assert len(at.expander) == 2 and not at.get("download_button")
    at.session_state[f"job_{jid}"] = True
    with patch.object(ui_common.st, "download_button", wraps=ui_common.st.download_button) as download:
        at.run()
    assert not at.exception
    assert not at.number_input
    download.assert_called_once()
    options = download.call_args.kwargs
    assert options["on_click"] == "ignore"
    assert options["file_name"] == archive.name
    assert options["mime"] == "application/zip"
    assert options["data"]() == archive.read_bytes()


def test_one_pixel_source(tmp_path, bundled):
    source = tmp_path / "thin.mp4"
    subprocess.run([bundled, "-v", "error", "-f", "lavfi", "-i", "testsrc=s=1x9:r=2:d=0.5",
                    "-c:v", "libx264", "-pix_fmt", "yuv444p", str(source)], check=True)
    out = tmp_path / "out.mp4"
    vt.render(source, out, vt.sample(vt.defaults(), 0), vt.probe(source))
    video = probe_streams(out)["streams"][0]
    assert (video["width"], video["height"]) == (2, 8)
    assert int(video["nb_frames"]) == 1
    assert float(video["duration"]) == .5


def test_failure_email_reports_delivery_and_attaches_log(tmp_path, monkeypatch):
    from integrations import mailer
    monkeypatch.setattr(config, "DB_PATH", tmp_path / "jobs.db")
    monkeypatch.setattr(config, "JOBS_ROOT", tmp_path)
    store.init_db()
    jid = store.create_job(store.KIND_TRANSFORM, label="Batch", notify_email="user@example.com")
    log = tmp_path / "transform_log.csv"
    log.write_text("Video,Status\na.mp4,done\n")
    result = dict(rendered=2, uploaded=1, upload_failed=1, drive_link=drive.folder_link("partial"),
                  log_path=str(log))
    messages = []
    monkeypatch.setattr(config, "mail_configured", lambda: True)
    monkeypatch.setattr(mailer, "_send_message", lambda message: messages.append(message) or True)
    assert mailer.send_job_notification(store.get_job(jid), store.STATUS_FAILED, result, "Drive quota")
    msg = messages[0]
    assert msg["To"] == "user@example.com"
    assert "Drive quota" in msg.get_body().get_content()
    assert result["drive_link"] in msg.get_body().get_content()
    assert next(msg.iter_attachments()).get_payload(decode=True) == log.read_bytes()
