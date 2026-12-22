"""Legacy integration scripts configure global services at import time."""
import subprocess
import sys

import pytest


class ScriptModule(pytest.Module):
    def collect(self):
        def run_script():
            result = subprocess.run([sys.executable, str(self.path)], capture_output=True, text=True,
                                    encoding="utf-8", errors="replace")
            assert result.returncode == 0, result.stdout + result.stderr

        yield pytest.Function.from_parent(self, name=self.path.stem, callobj=run_script)


# These standalone suites run assertions and change process state at import time.
# Explicit membership keeps collection of new pytest and unittest suites standard.
SCRIPT_TESTS = set("""
audio_layer batching bg_deal_job_wide bg_image_drive bg_video_layer caption_naming_e2e
caption_none caption_pool_parallel captions cta_after_promo drive drive_clips
drive_failover drive_identity drive_membership drive_throttle ffmpeg_threads gif_layer
i18n_ui job_purge migration multibatch_e2e music_plumbing music_scrape naming packing
parameter_presets parameter_presets_ui pipeline_e2e platform_scrapers presets
promo_alt_e2e promo_alt_layer promo_drive scraper script_generation script_length
selection speech_beats speech_engines store text_fit_box text_grid_e2e text_grids
upload_rendered_tool upload_resume upload_zip voice_captions worker_e2e workspace
zip_drive_tool
""".split())


def pytest_pycollect_makemodule(module_path, parent):
    if module_path.stem.removeprefix("test_") in SCRIPT_TESTS:
        return ScriptModule.from_parent(parent, path=module_path)
    return None
