"""Strict Offline Playwright UI Acceptance & Accessibility (UI-04) E2E test for OpenSolid v1.1.0.

Verifies:
- ZERO failed network requests (proving 100% offline UI — no external CDN/Google Fonts)
- ZERO uncaught page errors and ZERO browser console errors
- RU initial load: real 48 000,0 mm³, 3 loops, Asia/Almaty clock, ARIA tree/tablist
- KK locale: all 9 Kazakh special glyphs (Ә, Ғ, Қ, Ң, Ө, Ұ, Ү, Һ, І) + decimal comma
- EN locale + keyboard-only SLD-S03 (`height 12` -> 57,600.0 mm³)
- Real X32 12 mm contour confirm + propose route (intercepts HTTP 201 and asserts payload thicknessMm == 12)
- Real 200% zoom viewport (720x450) with programmatic horizontal-overflow check & visible focus indicator
- Offline mode outbox queue persistence across page reload
- Empty project -> new empty part -> arbitrary L-Polygon sketch -> solve -> Extrude -> Part -> save -> reload -> reopen persistence
- Saves screenshots to qa/evidence/screenshots/
"""

from __future__ import annotations

import json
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
ENGINE = os.environ.get("OPENSOLID_E2E_BROWSER", "chromium")
CHROME = "/usr/bin/google-chrome" if Path("/usr/bin/google-chrome").exists() else None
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
        "OPENSOLID_LOCAL_MODE": "true",
        "OPENSOLID_AUTO_SEED": "true",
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
    failed_requests: list[str] = []
    external_requests: list[str] = []
    x32_payloads: list[dict] = []

    try:
        wait_for_server()
        with sync_playwright() as p:
            browser = getattr(p, ENGINE).launch(
                executable_path=CHROME if ENGINE == "chromium" else None,
                headless=True,
                args=[] if ENGINE != "chromium" else [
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
            page.on(
                "requestfailed",
                lambda req: failed_requests.append(f"{req.url} ({req.failure})"),
            )
            page.on(
                "request",
                lambda req: (
                    external_requests.append(req.url)
                    if req.url.startswith("http") and not req.url.startswith(URL)
                    else None
                ),
            )

            def on_response(resp) -> None:
                if resp.url.endswith("/v1/transfers") and resp.request.method == "POST":
                    try:
                        body = json.loads(resp.request.post_data or "{}")
                        if body.get("kind") == "FaceLoops" and body.get("target") == "OpenLaser":
                            x32_payloads.append({"status": resp.status, "body": body})
                    except Exception:
                        pass

            page.on("response", on_response)

            page.goto(URL, wait_until="networkidle")
            page.wait_for_selector('[data-testid="volume-value"]', timeout=15000)
            page.wait_for_timeout(1000)

            # 1. RU initial load: 48 000,0 mm³ & 3 loops
            vol_ru = page.get_by_test_id("volume-value").inner_text()
            loops_ru = page.get_by_test_id("loops-value").inner_text()
            assert "48" in vol_ru and "000" in vol_ru and "," in vol_ru, f"Unexpected RU volume: {vol_ru}"
            assert loops_ru.strip() == "3", f"Expected 3 loops, got {loops_ru}"
            assert "Asia/Almaty" in page.get_by_test_id("almaty-clock").inner_text()
            assert page.locator('[role="tree"]').count() >= 1
            assert page.locator('[role="tablist"]').count() == 1
            page.screenshot(path=str(SHOTS / "01_studio_ru_s01.png"), full_page=False)

            # 2. Switch to Kazakh (KK) and verify ALL 9 Kazakh glyphs AND decimal comma
            page.select_option('select[aria-label="Language"]', "kk")
            page.wait_for_timeout(400)
            body_text_kk = page.inner_text("body")
            vol_kk = page.get_by_test_id("volume-value").inner_text()
            assert "," in vol_kk, f"Expected decimal comma in KK volume, got {vol_kk}"
            missing_glyphs = [g for g in KAZAKH_GLYPHS if g not in body_text_kk]
            assert not missing_glyphs, f"Missing Kazakh glyphs in KK UI: {missing_glyphs}"
            page.screenshot(path=str(SHOTS / "02_studio_kk.png"), full_page=False)

            # 3. Switch to EN & run SLD-S03 purely via keyboard command bar (`height 12` -> 57,600.0 mm³)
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

            # 4. Real X32 12 mm contour confirm (on Part tab) & propose transfer (on Routes tab)
            page.locator('#tab-props').click()
            page.wait_for_timeout(300)
            page.locator('[data-face="f_base:face:top"]').click()  # nothing is confirmed without a selected face
            page.locator("button", has_text="Confirm").first.click()
            page.wait_for_timeout(700)
            page.locator('#tab-routes').click()
            page.wait_for_timeout(300)
            page.locator("button", has_text="X32").first.click()
            page.wait_for_timeout(900)
            assert x32_payloads, "Expected X32 transfer request from UI"
            last_x32 = x32_payloads[-1]
            assert last_x32["status"] == 201, f"Expected X32 HTTP 201, got {last_x32}"
            submitted_t = last_x32["body"]["payload"]["thicknessMm"]
            assert abs(float(submitted_t) - 12.0) < 0.01, f"Expected X32 thicknessMm=12, got {submitted_t}"

            # 5. Real 200% zoom viewport check (720x450 logical) + horizontal overflow check + focus ring
            page.set_viewport_size({"width": 720, "height": 450})
            page.wait_for_timeout(500)
            overflow = page.evaluate("() => document.documentElement.scrollWidth - window.innerWidth")
            assert overflow <= 4, f"Horizontal overflow at 200% zoom (720x450): {overflow}px"
            page.get_by_test_id("cmd-input").focus()
            outline_style = page.get_by_test_id("cmd-input").evaluate(
                "el => getComputedStyle(el).outlineStyle"
            )
            assert outline_style != "none", f"Expected visible focus outline, got {outline_style}"
            page.screenshot(path=str(SHOTS / "04_studio_zoom_200pct.png"), full_page=False)

            # 6. Offline queue persistence across reload
            page.set_viewport_size({"width": 1440, "height": 900})
            page.wait_for_timeout(300)
            page.get_by_test_id("offline-toggle").click()
            page.get_by_test_id("cmd-input").fill("height 14")
            page.get_by_test_id("cmd-input").press("Enter")
            page.wait_for_timeout(500)
            outbox_before = page.get_by_test_id("outbox-count").inner_text()
            assert "1" in outbox_before, f"Expected outbox count 1 while offline, got {outbox_before}"
            page.reload(wait_until="networkidle")
            page.wait_for_selector('[data-testid="outbox-count"]', timeout=15000)
            outbox_after = page.get_by_test_id("outbox-count").inner_text()
            assert "1" in outbox_after, f"Expected outbox count 1 persisted across reload, got {outbox_after}"
            # Clear offline toggle for subsequent steps
            if "Offline" in page.get_by_test_id("offline-toggle").inner_text() or "Офлайн" in page.get_by_test_id("offline-toggle").inner_text():
                page.get_by_test_id("offline-toggle").click()
            page.wait_for_timeout(400)

            # 7. Arbitrary part workflow: empty project -> L-Polygon sketch -> Extrude -> real part -> reload -> reopen
            page.get_by_test_id("new-empty-project-btn").click()
            page.wait_for_timeout(700)
            page.get_by_test_id("empty-start-sketch-btn").click()
            page.wait_for_timeout(500)
            page.get_by_role("button", name="L-Polygon").click()
            page.wait_for_timeout(700)
            dof_text = page.get_by_test_id("sketch-dof-badge").inner_text()
            assert any(k in dof_text for k in ("DOF:", "Степени свободы:", "FULLY_CONSTRAINED")), f"Expected DOF badge in sketch editor, got {dof_text}"
            page.screenshot(path=str(SHOTS / "05_sketch_2d.png"), full_page=False)
            page.get_by_test_id("sketch-extrude-btn").click()
            page.wait_for_timeout(1500)
            vol_l = page.get_by_test_id("volume-value").inner_text()
            assert vol_l not in ("0,0 mm³", "0.0 mm³", "—"), f"Expected positive L-polygon volume, got {vol_l}"
            page.reload(wait_until="networkidle")
            page.wait_for_selector('[data-testid="volume-value"]', timeout=15000)
            page.wait_for_timeout(800)
            vol_after = page.get_by_test_id("volume-value").inner_text()
            assert vol_after not in ("0,0 mm³", "0.0 mm³", "—"), f"Expected persisted volume after reload, got {vol_after}"

            browser.close()

        assert not external_requests, f"Unexpected external network requests (must be 100% offline): {external_requests}"
        assert not failed_requests, f"Failed network requests detected: {failed_requests}"
        assert not page_errors, f"Uncaught page errors: {page_errors}"
        assert not console_errors, f"Browser console errors: {console_errors}"
        print(
            "Playwright v1.1 strict offline E2E PASSED "
            "(0 failed/external requests, RU/KK/EN, SLD-S01/S03, X32 12mm HTTP 201, "
            "9 KZ glyphs, 200% zoom overflow check, offline outbox persistence, L-polygon part editor)."
        )
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill()
        shutil.rmtree(tmp_dir, ignore_errors=True)


if __name__ == "__main__":
    main()
