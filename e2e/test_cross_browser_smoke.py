"""Cross-browser smoke test (Firefox + WebKit) against local OpenSolid server (WEB-01)."""

from __future__ import annotations

import os
import socket
import subprocess
import sys
import tempfile
import time
import urllib.request
from pathlib import Path

from playwright.sync_api import sync_playwright


def _find_bin(pattern_dir: str, name: str) -> str | None:
    root = Path("/opt/ms-playwright") / pattern_dir
    if not root.exists():
        return None
    for p in root.rglob(name):
        if p.is_file() and os.access(p, os.X_OK):
            return str(p)
    return None


def main() -> None:
    repo = Path(__file__).resolve().parents[1]
    ff_bin = _find_bin("firefox-1572", "firefox")
    wk_bin = _find_bin("webkit-2388", "pw_run.sh")
    print("DISCOVERED:", {"firefox": ff_bin, "webkit": wk_bin})

    with tempfile.TemporaryDirectory(prefix="os-xbrowser-") as d:
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            port = s.getsockname()[1]
        url = f"http://127.0.0.1:{port}"
        env = dict(
            os.environ,
            PYTHONPATH=str(repo / "backend"),
            OPENSOLID_LOCAL_MODE="true",
            OPENSOLID_AUTO_SEED="true",
            OPENSOLID_DATA_DIR=d,
            DATABASE_URL=f"sqlite:///{d}/xbrowser.db",
        )
        proc = subprocess.Popen(
            [sys.executable, "-m", "uvicorn", "app.main:app", "--host", "127.0.0.1", "--port", str(port), "--log-level", "warning"],
            cwd=str(repo),
            env=env,
        )
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        try:
            for _ in range(100):
                try:
                    with opener.open(url + "/healthz", timeout=2) as r:
                        if r.status == 200:
                            break
                except OSError:
                    time.sleep(0.2)
            else:
                raise RuntimeError("Server failed to start")

            results: dict[str, str] = {}
            with sync_playwright() as p:
                for name, launcher, exe in [
                    ("firefox", p.firefox, ff_bin),
                    ("webkit", p.webkit, wk_bin),
                ]:
                    if os.environ.get("OPENSOLID_E2E_BROWSER", name) != name:
                        continue
                    if not exe and Path(launcher.executable_path).exists():
                        exe = launcher.executable_path  # the build this Playwright version brought
                    if not exe:
                        results[name] = "SKIPPED (binary not found)"
                        continue
                    try:
                        kwargs = {"headless": True, "executable_path": exe}
                        browser = launcher.launch(**kwargs)
                        page = browser.new_page(viewport={"width": 1280, "height": 800})
                        page.goto(url, wait_until="networkidle", timeout=30000)
                        page.get_by_text("part_plate_01", exact=True).first.click()
                        vol = page.get_by_test_id("volume-value").inner_text(timeout=15000)
                        print(f"[{name}] loaded part_plate_01 volume-value={vol!r}")
                        assert "48" in vol, f"{name}: unexpected volume text {vol!r}"
                        results[name] = f"PASS ({vol})"
                        browser.close()
                    except Exception as exc:
                        print(f"[{name}] FAIL: {exc}")
                        results[name] = f"FAIL: {exc}"
            print("CROSS_BROWSER_RESULTS:", results)
            assert all(v.startswith("PASS") for v in results.values()), f"Cross-browser smoke failures: {results}"
        finally:
            proc.terminate()
            proc.wait(timeout=10)


if __name__ == "__main__":
    main()
