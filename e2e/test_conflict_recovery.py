"""SLD-CONFLICT browser tests: a refused online edit survives restarts and is resolved deliberately.

Real pieces: production frontend build, Chromium with an on-disk profile, uvicorn, SQLite file, OCCT.
"Restart" closes the browser and starts a new server process on the same database and profile.

    pytest e2e/test_conflict_recovery.py      (needs `npm run build` in frontend/)
    OPENSOLID_E2E_CHROME=/path/to/chrome      overrides the browser binary
    OPENSOLID_E2E_BROWSER=firefox             runs in Firefox instead of Chromium
    OPENSOLID_E2E_SHOTS=/dir                  saves screenshots
"""

from __future__ import annotations

import json
import os
import re
import socket
import sqlite3
import subprocess
import sys
import time
import urllib.error
import urllib.request
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from playwright.sync_api import BrowserContext, Page, Playwright, expect, sync_playwright

ROOT = Path(__file__).resolve().parents[1]
CHROME = os.environ.get("OPENSOLID_E2E_CHROME") or (
    "/usr/bin/google-chrome" if Path("/usr/bin/google-chrome").exists() else None
)
SHOTS = os.environ.get("OPENSOLID_E2E_SHOTS")
ENGINE = os.environ.get("OPENSOLID_E2E_BROWSER", "chromium")
CHROMIUM_ARGS = ["--no-sandbox", "--disable-dev-shm-usage", "--use-gl=angle", "--use-angle=swiftshader",
                 "--enable-unsafe-swiftshader"]
PART = "part_plate_01"
OUTBOX = "opensolid_offline_outbox_v1"  # the one list of releases before 1.2.0-rc6, still imported
ENTRY = "opensolid_outbox_v2:"  # one key per edit
QUEUE = f"""(() => Object.keys(localStorage).filter((k) => k.startsWith('{ENTRY}'))
    .map((k) => JSON.parse(localStorage.getItem(k))).sort((a, b) => a.seq - b.seq))()"""
expect.set_options(timeout=20000)  # software rendering and OCCT on a busy machine


class Stand:
    """One isolated server with its own database plus browser A with a persistent profile."""

    def __init__(self, pw: Playwright, tmp: Path) -> None:
        self.pw, self.tmp, self.db = pw, tmp, tmp / "e2e.db"
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            self.port = s.getsockname()[1]
        self.url = f"http://127.0.0.1:{self.port}"
        self.contexts: list[BrowserContext] = []
        self.page_errors: list[str] = []
        self.server_errors: list[str] = []
        self.start_server()

    def start_server(self) -> None:
        env = {
            **os.environ,
            "PYTHONPATH": os.pathsep.join(p for p in (str(ROOT / "backend"), os.environ.get("PYTHONPATH", "")) if p),
            "OPENSOLID_DATA_DIR": str(self.tmp),
            "OPENSOLID_LOCAL_MODE": "true",
            "OPENSOLID_AUTO_SEED": "true",
            "DATABASE_URL": f"sqlite:///{self.db}",
        }
        with open(self.tmp / "server.log", "a") as log:
            self.proc = subprocess.Popen(
                [sys.executable, "-m", "uvicorn", "app.main:app", "--port", str(self.port), "--log-level", "warning"],
                cwd=self.tmp, env=env, stdout=log, stderr=subprocess.STDOUT,
            )
        deadline = time.monotonic() + 60
        while time.monotonic() < deadline and self.proc.poll() is None:
            try:
                with urllib.request.urlopen(self.url + "/healthz", timeout=2):
                    return
            except OSError:
                time.sleep(0.1)
        self.proc.kill()
        raise RuntimeError(f"server did not start: {(self.tmp / 'server.log').read_text()[-2000:]}")

    def stop_server(self) -> None:
        self.proc.terminate()
        self.proc.wait(15)

    def open(self, profile: str = "A", ready: str = "volume-value", clock: bool = False) -> Page:
        ctx = getattr(self.pw, ENGINE).launch_persistent_context(
            str(self.tmp / f"profile_{profile}"),
            executable_path=CHROME if ENGINE == "chromium" else None,
            headless=True,
            viewport={"width": 1440, "height": 900},
            args=CHROMIUM_ARGS if ENGINE == "chromium" else [],
        )
        self.contexts.append(ctx)
        page = ctx.pages[0]
        page.on("pageerror", lambda e: self.page_errors.append(str(e)))
        page.on("response", lambda r: self.server_errors.append(f"{r.status} {r.url}") if r.status >= 500 else None)
        if clock:
            page.clock.install()
        page.goto(self.url)
        expect(page.get_by_test_id(ready)).to_be_visible()
        page.wait_for_load_state("networkidle")
        if clock:  # from here on time passes only when the test says so, however slow the machine is
            page.clock.pause_at(page.evaluate("Date.now() / 1000 + 1"))  # seconds
        return page

    def restart(self, page: Page, ready: str = "volume-value", clock: bool = False) -> Page:
        page.context.close()
        self.contexts.remove(page.context)
        self.stop_server()
        self.start_server()
        return self.open(ready=ready, clock=clock)

    def api(self, path: str, body: Any = None, user: str = "usr_b", role: str = "editor", **headers: str) -> Any:
        req = urllib.request.Request(
            self.url + path,
            data=None if body is None else json.dumps(body).encode(),
            headers={"Content-Type": "application/json", "X-Org-Id": "org_local", "X-User-Id": user,
                     "X-User-Role": role, **headers},
        )
        with urllib.request.urlopen(req, timeout=20) as r:
            return json.load(r)

    def part(self, artifact_id: str = PART) -> dict[str, Any]:
        a = self.api(f"/v1/artifacts/{artifact_id}")
        return {"rev": a["currentRev"], "h": height(a["snapshot"]), "volume": round(a["metrics"]["volumeMm3"], 1)}

    def save_as_b(self, h: float) -> None:
        a = self.api(f"/v1/artifacts/{PART}")
        a["snapshot"]["features"][0]["parameters"]["distance"] = h
        self.api(f"/v1/artifacts/{PART}/revisions", {"snapshot": a["snapshot"]}, **{"If-Match": f'"{a["currentRev"]}"'})

    def sql(self, query: str) -> list[tuple]:
        with sqlite3.connect(self.db) as c:
            return c.execute(query).fetchall()

    def close(self) -> None:
        for ctx in self.contexts:
            ctx.close()
        self.stop_server()


@pytest.fixture()
def stand(tmp_path: Path) -> Iterator[Stand]:
    with sync_playwright() as pw:
        s = Stand(pw, tmp_path)
        try:
            yield s
            assert not s.page_errors, s.page_errors
            assert not s.server_errors, s.server_errors
            log = (tmp_path / "server.log").read_text(errors="replace")
            # Windows: asyncio reports a browser that hangs up in the middle of a connection
            log = re.sub(r"Exception in callback _Proactor.*?ConnectionResetError[^\n]*\n", "", log, flags=re.S)
            assert "Traceback" not in log, log[-2000:]
        finally:
            s.close()


def height(snapshot: dict[str, Any]) -> float:
    return snapshot["features"][0]["parameters"]["distance"]


def edit(page: Page, h: float) -> None:
    cmd = page.get_by_test_id("cmd-input")
    cmd.fill(f"height {h}")
    cmd.press("Enter")


def stored(page: Page) -> list[dict[str, Any]]:
    return page.evaluate(f"() => {QUEUE}")


def show_revisions(page: Page) -> None:
    page.locator("#tab-revs").click()


def expect_versions(page: Page, mine: str, server: str) -> None:
    expect(page.get_by_test_id("conflict-item")).to_have_count(1)
    expect(page.get_by_test_id("conflict-row")).to_have_count(1)
    expect(page.get_by_test_id("conflict-local")).to_have_text(re.compile(rf"Моя правка: {mine} мм"))
    expect(page.get_by_test_id("conflict-server")).to_have_text(re.compile(rf"На сервере: {server} мм"))


def expect_queue(page: Page, n: int) -> None:
    expect(page.get_by_test_id("outbox-count")).to_have_text(re.compile(rf": {n}$"))


def shot(page: Page, name: str) -> None:
    if SHOTS:
        page.get_by_test_id("conflict-panel").scroll_into_view_if_needed()
        page.screenshot(path=str(Path(SHOTS) / f"{name}.png"))


def refused_14_against_13(s: Stand) -> Page:
    a = s.open()
    s.save_as_b(13)
    edit(a, 14)
    expect(a.get_by_test_id("conflict-item")).to_be_visible()
    return a


def test_14_against_13_survives_restart_and_merges_the_chosen_edit(stand: Stand) -> None:
    s = stand
    # Both edits are made in real browser windows
    a, b = s.open("A"), s.open("B")
    edit(b, 13)
    expect(b.get_by_test_id("volume-value")).to_have_text(re.compile(r"62\s400,0"))
    edit(a, 14)

    expect_versions(a, "14", "13")
    expect(a.get_by_role("alert").first).to_contain_text("Ваша правка сохранена")
    expect(a.get_by_test_id("volume-value")).to_have_text(re.compile(r"62\s400,0"))
    expect_queue(a, 1)
    entry = stored(a)[0]
    assert height(entry["body"]) == 14
    assert (entry["orgId"], entry["userId"], entry["projectId"], entry["artifactId"], entry["status"]) == (
        "org_local", "usr_local_admin", "proj_opensolid_demo", PART, "needs_resolution",
    )
    shot(a, "1_after_412")

    a = s.restart(a)
    assert s.part() == {"rev": 1, "h": 13, "volume": 62400.0}, "restart must not apply the edit by itself"
    assert stored(a) == [entry]
    expect_queue(a, 1)
    expect(a.get_by_test_id("conflict-indicator")).to_contain_text("1")
    a.get_by_test_id("conflict-indicator").click()
    expect_versions(a, "14", "13")
    shot(a, "2_after_restart")
    assert s.api("/v1/conflicts") == [], "another user must not receive the edit"

    # No default answer: merging needs an explicit choice
    expect(a.get_by_test_id("conflict-merge")).to_be_disabled()
    a.get_by_test_id("conflict-local").click()
    a.get_by_test_id("conflict-merge").click()
    expect_queue(a, 0)
    expect(a.get_by_test_id("volume-value")).to_have_text(re.compile(r"67\s200,0"))
    expect(a.get_by_test_id("conflict-item")).to_have_count(0)
    assert s.part() == {"rev": 2, "h": 14, "volume": 67200.0}

    a = s.restart(a)
    assert s.part()["rev"] == 2 and stored(a) == []
    assert s.sql("SELECT status FROM conflicts") == [("resolved_merge",)]


def test_server_change_during_comparison_requires_new_comparison(stand: Stand) -> None:
    s = stand
    a = refused_14_against_13(s)
    a.get_by_test_id("conflict-local").click()
    s.save_as_b(15)
    a.get_by_test_id("conflict-merge").click()

    expect(a.get_by_test_id("conflict-stale")).to_be_visible()
    expect(a.get_by_test_id("conflict-merge")).to_be_disabled()
    assert s.part() == {"rev": 3, "h": 15, "volume": 72000.0}
    assert height(stored(a)[0]["body"]) == 14

    a = s.restart(a)
    show_revisions(a)
    expect(a.get_by_test_id("conflict-stale")).to_be_visible()
    a.get_by_test_id("conflict-refresh").click()
    expect_versions(a, "14", "15")
    # The earlier choice was made against 13 mm and must not carry over
    expect(a.get_by_test_id("conflict-local").locator("input")).not_to_be_checked()
    expect(a.get_by_test_id("conflict-merge")).to_be_disabled()
    a.get_by_test_id("conflict-local").click()
    a.get_by_test_id("conflict-merge").click()
    expect_queue(a, 0)
    assert s.part() == {"rev": 4, "h": 14, "volume": 67200.0}


def test_copy_keeps_my_version_and_leaves_the_server_part_alone(stand: Stand) -> None:
    s = stand
    a = refused_14_against_13(s)
    a = s.restart(a)
    show_revisions(a)
    a.get_by_test_id("conflict-copy").click()
    expect_queue(a, 0)
    expect(a.get_by_test_id("volume-value")).to_have_text(re.compile(r"67\s200,0"))
    [(copy_id,)] = s.sql("SELECT resolution_artifact_id FROM conflicts")
    assert copy_id != PART
    assert s.part(copy_id) == {"rev": 1, "h": 14, "volume": 67200.0}
    assert s.part() == {"rev": 2, "h": 13, "volume": 62400.0}


def test_dropping_my_edit_needs_separate_confirmation(stand: Stand) -> None:
    s = stand
    a = refused_14_against_13(s)
    # The notice and the server's part arrive after the panel and move what is below them: a click made before
    # that lands next to the choice. A person chooses on a screen that has come to rest
    expect(a.get_by_role("alert").first).to_contain_text("Ваша правка сохранена")
    expect(a.get_by_test_id("volume-value")).to_have_text(re.compile(r"62\s400,0"))
    a.get_by_test_id("conflict-server").click()
    expect(a.get_by_test_id("conflict-server").locator("input")).to_be_checked()
    expect(a.get_by_test_id("conflict-merge")).to_be_disabled()
    a.get_by_test_id("conflict-drop-local").check()
    a.get_by_test_id("conflict-merge").click()
    expect_queue(a, 0)
    assert s.part()["h"] == 13


def test_lost_response_of_merge_can_be_repeated_without_second_revision(stand: Stand) -> None:
    s = stand
    a = refused_14_against_13(s)
    a.get_by_test_id("conflict-local").click()

    def lose_response(route) -> None:
        route.fetch()
        route.abort()

    a.route("**/resolve", lose_response, times=1)
    a.get_by_test_id("conflict-merge").click()
    # The server has merged, the client does not know: the edit must stay available
    expect(a.get_by_test_id("preserved-edit")).to_be_visible()
    assert s.part()["rev"] == 3 and height(stored(a)[0]["body"]) == 14
    a.get_by_test_id("edit-compare").click()
    expect(a.get_by_test_id("conflict-item")).to_be_visible()
    expect(a.get_by_test_id("conflict-row")).to_have_count(0)
    assert s.part()["rev"] == 3


def test_edit_refused_with_409_is_kept_and_can_be_compared(stand: Stand) -> None:
    s = stand
    a = s.open()
    s.api(f"/v1/artifacts/{PART}/status", {"targetStatus": "in_review"})
    edit(a, 14)
    expect(a.get_by_test_id("preserved-edit")).to_contain_text("REVISION_IMMUTABLE")
    a = s.restart(a)
    show_revisions(a)
    a.get_by_test_id("edit-compare").click()
    expect_versions(a, "14", "10")
    a.get_by_test_id("conflict-local").click()
    a.get_by_test_id("conflict-merge").click()
    expect_queue(a, 0)
    assert s.part() == {"rev": 2, "h": 14, "volume": 67200.0}
    assert s.sql(f"SELECT status FROM revisions WHERE artifact_id='{PART}' ORDER BY rev") == [("in_review",), ("draft",)]


def test_edit_refused_for_lack_of_rights_is_kept(stand: Stand) -> None:
    s = stand
    a = s.open()
    grant = lambda role: s.api("/v1/memberships", {"userId": "usr_local_admin", "role": role}, user="usr_boss", role="admin")  # noqa: E731
    grant("reader")
    edit(a, 14)
    a.wait_for_function(f"() => {QUEUE}[0]?.status === 'stopped_403'")
    assert height(stored(a)[0]["body"]) == 14
    grant("editor")
    a = s.restart(a)
    show_revisions(a)
    a.get_by_test_id("edit-compare").click()
    expect_versions(a, "14", "10")
    assert s.part()["h"] == 10


def test_interrupted_and_offline_edits_reach_the_same_comparison(stand: Stand) -> None:
    s = stand
    a = s.open()
    # The window is closed while the request is on its way: nothing reaches the server
    a.route("**/rebuild", lambda route: None)
    edit(a, 14)
    expect_queue(a, 1)
    s.save_as_b(13)
    a = s.restart(a)
    expect_versions_after_send = a.get_by_test_id("conflict-item")
    expect(expect_versions_after_send).to_be_visible()
    expect_versions(a, "14", "13")
    a.get_by_test_id("conflict-copy").click()
    expect_queue(a, 0)

    a.get_by_text(PART, exact=True).first.click()
    expect(a.get_by_test_id("volume-value")).to_have_text(re.compile(r"62\s400,0"))
    a.get_by_test_id("offline-toggle").click()
    edit(a, 16)
    expect_queue(a, 1)
    s.save_as_b(17)
    a.get_by_test_id("offline-toggle").click()
    expect_versions(a, "16", "17")


def test_new_part_from_sketch_is_created_whole_even_with_queueing_on(stand: Stand) -> None:
    s = stand
    a = s.open()
    n = len(s.sql("SELECT 1 FROM artifacts"))
    a.get_by_test_id("offline-toggle").click()
    a.get_by_test_id("new-empty-project-btn").click()
    a.get_by_test_id("empty-start-sketch-btn").click()
    a.get_by_test_id("sketch-preset-l").click()
    a.get_by_test_id("sketch-extrude-btn").click()
    expect(a.get_by_test_id("volume-value")).to_have_text(re.compile(r"[1-9]"))
    expect_queue(a, 0)
    assert len(s.sql("SELECT 1 FROM artifacts")) == n + 1


def test_other_user_and_lost_rights_do_not_reveal_the_edit(stand: Stand) -> None:
    s = stand
    a = refused_14_against_13(s)
    # An edit another user left in the same browser profile
    a.evaluate(
        f"""() => {{
            const other = {{...{QUEUE}[0], id: 'obx-other', idempotencyKey: 'other', userId: 'usr_other',
                     artifactId: 'part_secret', conflictId: undefined, status: 'pending', seq: 99}};
            localStorage.setItem('{ENTRY}obx-other', JSON.stringify(other));
        }}"""
    )
    a = s.restart(a)
    show_revisions(a)
    expect(a.get_by_test_id("conflict-item")).to_be_visible()
    expect_queue(a, 1)
    expect(a.locator("body")).not_to_contain_text("part_secret")
    assert [e["status"] for e in stored(a) if e["userId"] == "usr_other"] == ["pending"], "neither sent nor changed"

    s.api("/v1/memberships", {"userId": "usr_local_admin", "role": "reader"}, user="usr_boss", role="admin")
    # A reader has no draft part on the screen, so wait for the refusal instead of the part volume
    a = s.restart(a, ready="outbox-count")
    expect(a.get_by_role("alert").first).to_contain_text("FORBIDDEN")
    show_revisions(a)
    a.wait_for_load_state("networkidle")
    expect(a.get_by_test_id("conflict-item")).to_have_count(0)
    assert [height(e["body"]) for e in stored(a) if e["userId"] == "usr_local_admin"] == [14]
    # The edit itself is not destroyed: it is back as soon as the rights are
    s.api("/v1/memberships", {"userId": "usr_local_admin", "role": "editor"}, user="usr_boss", role="admin")
    a = s.restart(a)
    show_revisions(a)
    expect_versions(a, "14", "13")
