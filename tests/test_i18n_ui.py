"""Exercise language switching on the real Streamlit pages and form state."""
import io
import os
from pathlib import Path
import string
import sys
import tempfile
from unittest import TestCase
from unittest.mock import patch

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
os.environ["BVG_IGNORE_DOTENV"] = "1"
os.environ["BVG_JOBS_ROOT"] = tempfile.mkdtemp(prefix="i18n_ui_")

from openpyxl import Workbook
from streamlit.testing.v1 import AppTest
from streamlit.testing.v1.util import patch_config_options

from i18n import chinese_catalog
import parameter_presets
import video_transform as vt
from jobs import store


def control(kind, label):
    return next(item for item in getattr(at, kind) if item.label == label)


def run():
    at.run()
    assert not at.exception, [(e.message, e.stack_trace) for e in at.exception]


def lang_param():
    # Newer AppTest versions return each query param as a list of values.
    value = at.query_params["lang"]
    return value[-1] if isinstance(value, list) else value


at = AppTest.from_file(str(ROOT / "app.py"), default_timeout=30).run()
assert not at.exception
assert at.title[0].value == "🎬 Bulk Marketing Video Generator"
control("slider", "Background video opacity (%)").set_value(17)
control("radio", "Layout mode").set_value("split")
control("selectbox", "Default artistic style").select("neon")
control("text_input", "Preset name").set_value("Layout")
wb = Workbook()
wb.active.append(["Headline"])
wb.active.append(["Keep original marketing text"])
buffer = io.BytesIO()
wb.save(buffer)
control("file_uploader", "Excel file (.xlsx)").set_value(
    ("campaign.xlsx", buffer.getvalue(), parameter_presets.MIME))
control("file_uploader", "Promo video(s) (MP4) — up to 600").set_value(
    [("promo.mp4", b"not rendered in this test", "video/mp4")])
run()
control("text_input", "Batch name (optional)").set_value("Campaign 原文")
run()
upload_ids = [item.proto.id for item in at.get("file_uploader")]
at.session_state["row_edits"] = {1: {"Headline_X": 321}}

at.button(key="switch_language").click()
run()
assert at.session_state["ui_language"] == "zh-CN"
assert lang_param() == "zh-CN"
assert at.title[0].value == "🎬 批量营销视频生成器"
assert control("slider", "背景视频不透明度（%）").value == 17
assert control("radio", "布局模式").value == "split"
assert control("radio", "布局模式").options == ["自由布局（分别放置各元素）", "左右分屏（并排显示）"]
assert control("selectbox", "默认艺术样式").value == "neon"
assert control("text_input", "批次名称（可选）").value == "Campaign 原文"
assert control("file_uploader", "Excel 文件（.xlsx）").value.name == "campaign.xlsx"
assert [item.proto.id for item in at.get("file_uploader")] == upload_ids
assert at.session_state["row_edits"] == {1: {"Headline_X": 321}}
assert any("Keep original marketing text" in str(item.value) for item in at.dataframe)

control("button", "保存为新预设").click()
run()
assert any(item.value == "已保存 Layout。" for item in at.success)
assert control("selectbox", "已保存的参数预设").options == ["Layout"]
assert parameter_presets.list_presets()[0]["values"]["default_style"] == "neon"

at.button(key="switch_language").click()
run()
assert at.title[0].value == "🎬 Bulk Marketing Video Generator"
assert control("slider", "Background video opacity (%)").value == 17
assert control("selectbox", "Default artistic style").value == "neon"
assert control("file_uploader", "Excel file (.xlsx)").value.name == "campaign.xlsx"
assert at.session_state["row_edits"] == {1: {"Headline_X": 321}}
at.button(key="switch_language").click()
run()

# Exercise the live Jobs page as well as its empty state.
job_id = store.create_job(store.KIND_RENDER, label="Campaign 原文")
assert store.claim_next_job()["id"] == job_id
store.set_stage(job_id, "downloading background images 1/3")

for page, title in (
    ("pages/1_Jobs.py", "📋 任务"),
    ("pages/2_Scraper.py", "🎵 素材抓取"),
    ("pages/3_Setup.py", "🔧 设置与诊断"),
    ("pages/4_Video_Transform.py", "🎞️ 批量视频处理"),
):
    at.switch_page(page)
    run()
    assert at.title[0].value == title
    assert at.button(key="switch_language").label == "English"
    assert lang_param() == "zh-CN"
    if page == "pages/1_Jobs.py":
        assert any("Campaign 原文" in item.label for item in at.expander)
        assert at.get("progress")[0].proto.text == "正在下载背景图片 1/3"
        at.button(key="switch_language").click()
        run()
        assert at.get("progress")[0].proto.text == "downloading background images 1/3"
        at.button(key="switch_language").click()
        run()
    if page == "pages/2_Scraper.py":
        control("radio", "抓取内容").set_value("music")
        run()
        control("checkbox", "裁剪每首曲目").check()
        run()
        control("number_input", "开始时间（秒）").set_value(3.5)
        run()
        at.button(key="switch_language").click()
        run()
        assert control("number_input", "Start at (s)").value == 3.5
        at.button(key="switch_language").click()
        run()

    if page == "pages/4_Video_Transform.py":
        assert not at.error
        control("slider", "缩放（%）").set_range(105, 118)
        control("file_uploader", "输入视频").set_value([("sample.mp4", (ROOT / "static/promo.mp4").read_bytes(), "video/mp4")])
        control("number_input", "每个输入视频的版本数").set_value(2)
        run()
        at.button(key="switch_language").click()
        run()
        assert not at.error
        assert tuple(control("slider", "Zoom (%)").value) == (105, 118)
        assert control("file_uploader", "Input videos").value[0].name == "sample.mp4"
        control("button", "Preview frames").click()
        run()
        assert not at.error
        preview_seed = at.session_state["vt_preview_result"]["params"]["Seed"]
        assert at.session_state["vt_preview_result"]["after"].startswith(b"\x89PNG")
        control("button", "🎲 Re-roll random sample").click()
        run()
        assert at.session_state["vt_preview_result"]["params"]["Seed"] != preview_seed
        control("button", "Render 5s preview clip (with audio)").click()
        run()
        assert not at.error and at.get("video")
        control("button", "Queue transform job").click()
        run()
        assert not at.error
        submitted = store.list_jobs(kinds=[store.KIND_TRANSFORM])[0]
        assert [i["name"] for i in store.list_items(submitted["id"])] == ["sample_v01.mp4", "sample_v02.mp4"]
        staged = store.assets_dir(submitted["id"]) / "inputs" / "sample.mp4"
        assert staged.read_bytes() == (ROOT / "static/promo.mp4").read_bytes()
        control("text_input", "Preset name").set_value("My transform")
        run()
        control("button", "Save preset").click()
        run()
        import transform_presets
        custom = transform_presets.records()[-1]
        assert custom["name"] == "My transform"
        with patch_config_options({"global.disableWidgetStateDuplicationWarning": False}), \
             TestCase().assertNoLogs("streamlit.elements.lib.policies", level="WARNING"):
            for preset in (r for r in transform_presets.records() if r["builtin"]):
                control("selectbox", "Preset").select(preset["id"])
                control("button", "Load preset").click()
                run()
                assert not at.error and not at.warning
                assert control("number_input", "Variants per input video").value == preset["variants"]
                assert "vt_BGM_Track" not in at.session_state
                for key, spec in vt.NUMBERS.items():
                    value = at.session_state[f"vt_{key}"]
                    assert value == tuple(preset["settings"][key])
                    assert all(type(endpoint) is type(spec.default) for endpoint in value), key
        control("selectbox", "Preset").select(custom["id"])
        control("button", "Load preset").click()
        run()
        assert tuple(control("slider", "Zoom (%)").value) == (105, 118)
        control("button", "Delete preset").click()
        run()
        assert all(r["builtin"] for r in transform_presets.records())

        control("radio", "Video source").set_value("Google Drive folder")
        run()
        control("text_input", "Video folder link or ID").set_value("source")
        run()
        entries = [{"id": "v", "path": "nested/video.mp4", "name": "video.mp4", "size": 20}]
        with patch("integrations.drive.list_videos", return_value=entries) as listing:
            control("button", "List videos").click()
            run()
            run()
            assert listing.call_count == 1
            assert control("selectbox", "Preview video").value == "nested/video.mp4"
        with patch("integrations.drive.list_videos", side_effect=ValueError("offline")):
            control("button", "List videos").click()
            run()
            assert at.error and control("button", "Queue transform job").disabled
            assert not at.selectbox(key="vt_preset").disabled

# A bookmarked language survives a new browser session; invalid input defaults to English.
for requested, expected in (("zh-CN", "🎬 批量营销视频生成器"),
                            ("invalid", "🎬 Bulk Marketing Video Generator")):
    at = AppTest.from_file(str(ROOT / "app.py"), default_timeout=30)
    at.query_params["lang"] = requested
    run()
    assert at.title[0].value == expected

# Validate format placeholders in the real catalog, including reordered values.
assert chinese_catalog()["Built-in presets are read-only."] == "内置预设为只读。"
formatter = string.Formatter()
for english, chinese in chinese_catalog().items():
    original = [field for _, field, _, _ in formatter.parse(english) if field is not None]
    translated = [field for _, field, _, _ in formatter.parse(chinese) if field is not None]
    assert sorted(original) == sorted(translated), (english, chinese)
print("ALL LANGUAGE UI TESTS PASSED")
