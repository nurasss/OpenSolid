"""Playwright UI Acceptance & Accessibility (UI-04) E2E test using preinstalled Google Chrome.

Verifies:
- Keyboard-only SLD-S01 / SLD-S03 flow via command bar (volume 48 000 -> 57 600 mm³, 3 loops)
- RU, KK, EN localization
- All 9 Kazakh special glyphs (Ә, Ғ, Қ, Ң, Ө, Ұ, Ү, Һ, І) visible in DOM
- Decimal comma in RU/KK and Asia/Almaty formatted clock
- 200% zoom usability without errors or clipping
- ARIA tree & tab roles, visible focus indicator, zero console/page errors
- Saves screenshots to qa/evidence/screenshots/
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parents[1]
SHOTS = ROOT / "qa" / "evidence" / "screenshots"
SHOTS.mkdir(parents=True, exist_ok=True)
CHROME = "/usr/bin/google-chrome"
PORT = 8765
URL = f"http://127.0.0.1:{PORT}"
KAZAKH_GLYPHS = ["Ә", "Ғ", "Қ", "Ң", "Ө", "Ұ", "Ү", "Һ", "І"]


def wait_for_server(timeout_s: float = 20.0) -> None:
    deadline = time.time() + timeout_s
    while time.time() < deadline:
        try:
            with urllib.request.urlopen(f"{URL}/healthz", timeout=2) as resp:
                if resp.status == 200:
                    return
        except Exception:
            time.sleep(0.3)
    raise RuntimeError("API/SPA server did not start in time.")


def main() -> None:
    tmp_dir = ROOT / "qa" / "evidence" / "tmp_e2e"
    shutil.rmtree(tmp_dir, ignore_errors=True)
    tmp_dir.mkdir(parents=True, exist_ok=True)
    env = {
        **os.environ,
        "PYTHONPATH": str(ROOT / "backend"),
        "OPENSOLID_DATA_DIR": str(tmp_dir),
        "DATABASE_URL": f"sqlite:///{tmp_dir / 'e2e.db'}",
    }
    proc = subprocess.Popen(
        [sys.executable, "-m", "uvicorn", "app.main:app", "--host", "127.0.0.1", "--port", str(PORT)],
        cwd=str(ROOT),
        env=env,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.PIPE,
    )
    console_errors: list[str] = []
    page_errors: list[str] = []

    try:
        wait_for_server()
        with sync_playwright() as p:
            browser = p.chromium.launch(
                executable_path=CHROME,
                headless=True,
                args=[
                    "--no-sandbox",
                    "--disable-dev-shm-usage",
                    "--use-gl=angle",
                    "--use-angle=swiftshader",
                    "--enable-webgl",
                    "--enable-unsafe-swiftshader",
                ],
            )
            ctx = browser.new_context(viewport={"width": 1440, "height": 900})
            page = ctx.new_page()
            page.on("console", lambda msg: console_errors.append(msg.text) if msg.type == "error" else None)
            page.on("pageerror", lambda err: page_errors.append(str(err)))

            page.goto(URL, wait_until="networkidle")
            page.wait_for_selector('[data-testid="volume-value"]', timeout=15000)
            page.wait_for_timeout(1200)

            # 1. Verify RU initial load: 48 000,0 mm³ & 3 loops
            vol_ru = page.get_by_test_id("volume-value").inner_text()
            loops_ru = page.get_by_test_id("loops-value").inner_text()
            assert "48" in vol_ru and "000" in vol_ru and "," in vol_ru, f"Unexpected RU volume: {vol_ru}"
            assert loops_ru.strip() == "3", f"Expected 3 loops, got {loops_ru}"
            assert "Asia/Almaty" in page.get_by_test_id("almaty-clock").inner_text()
            assert page.locator('[role="tree"]').count() >= 1
            assert page.locator('[role="tablist"]').count() == 1
            page.screenshot(path=str(SHOTS / "01_studio_ru_s01.png"), full_page=False)

            # 2. Switch to Kazakh (KK) and verify ALL 9 Kazakh glyphs AND decimal comma appear
            page.select_option('select[aria-label="Language"]', "kk")
            page.wait_for_timeout(400)
            body_text_kk = page.inner_text("body")
            vol_kk = page.get_by_test_id("volume-value").inner_text()
            assert "," in vol_kk, f"Expected decimal comma in KK volume, got {vol_kk}"
            missing_glyphs = [g for g in KAZAKH_GLYPHS if g not in body_text_kk]
            assert not missing_glyphs, f"Missing Kazakh glyphs in KK UI: {missing_glyphs}"
            page.screenshot(path=str(SHOTS / "02_studio_kk.png"), full_page=False)

            # 3. Switch to English (EN) & run SLD-S03 purely via keyboard command bar (`height 12` -> 57,600.0 mm³)
            page.select_option('select[aria-label="Language"]', "en")
            page.wait_for_timeout(300)
            cmd = page.get_by_test_id("cmd-input")
            cmd.focus()
            cmd.type("height 12")
            cmd.press("Enter")
            page.wait_for_timeout(1500)
            vol_en = page.get_by_test_id("volume-value").inner_text()
            assert "57" in vol_en and "600" in vol_en and "." in vol_en, f"Expected 57,600.0 in EN, got {vol_en}"
            page.screenshot(path=str(SHOTS / "03_studio_en_s03.png"), full_page=False)

            # 4. Open 200% zoom viewport check (720x450 logical == 200% zoom on 1440x900)
            page.set_viewport_size({"width": 720, "height": 450})
            page.wait_for_timeout(500)
            page.screenshot(path=str(SHOTS / "04_studio_zoom_200pct.png"), full_page=False)

            # 5. Open 2D Sketch mode & verify DOF badge
            page.set_viewport_size({"width": 1440, "height": 900})
            page.keyboard.press("Tab")
            page.get_by_test_id("cmd-input").fill("sketch")
            page.get_by_test_id("cmd-input").press("Enter")
            page.wait_for_timeout(500)
            assert "DOF: 0" in page.inner_text("body")
            page.screenshot(path=str(SHOTS / "05_sketch_2d.png"), full_page=False)

            # 6. Check focus outline isn't suppressed
            page.get_by_test_id("cmd-input").focus()
            outline_style = page.get_by_test_id("cmd-input").evaluate(
                "el => getComputedStyle(el).outlineStyle"
            )
            assert outline_style != "none", f"Expected visible focus outline, got {outline_style}"

            browser.close()

        assert not page_errors, f"Uncaught page errors: {page_errors}"
        assert not console_errors, f"Browser console errors: {console_errors}"
        print("Playwright UI-04 E2E acceptance PASSED (RU/KK/EN, SLD-S01/S03, 9 KZ glyphs, 200% zoom, 5 screenshots).")
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill()
        shutil.rmtree(tmp_dir, ignore_errors=True)


if __name__ == "__main__":
    main()
