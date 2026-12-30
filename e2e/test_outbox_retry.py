"""SLD-RETRY browser tests: stored edits are repeated on time, in order, once, and only with rights.

Same stand as test_conflict_recovery.py. The clock of the page is controlled; failures of the network
and answers 401/429/503 are emulated at the browser boundary, everything else is the real server.
"""

from __future__ import annotations

import json
import urllib.error
from typing import Any

from playwright.sync_api import Page, Route, expect
from test_conflict_recovery import OUTBOX, PART, QUEUE, Stand, edit, expect_queue, height, stand, stored

__all__ = ["stand"]
expect.set_options(timeout=60000)


class Gate:
    """Counts rebuild commands and answers with `status` ("drop" cuts the connection) until opened."""

    def __init__(self, page: Page, status: int | str, **headers: str) -> None:
        self.status: int | str | None = status
        self.headers = headers
        self.sent: list[tuple[float, str]] = []
        page.route("**/rebuild", self.handle)

    def handle(self, route: Route) -> None:
        body = json.loads(route.request.post_data or "{}")
        self.sent.append((height(body), route.request.headers["idempotency-key"]))
        if self.status is None:
            route.continue_()
        elif self.status == "drop":
            route.abort("internetdisconnected")
        else:
            problem = {"status": self.status, "code": f"EMULATED_{self.status}", "detail": "emulated"}
            route.fulfill(status=int(self.status), headers=self.headers, body=json.dumps(problem))


def expect_status(page: Page, status: str, attempts: int = 0) -> None:
    page.wait_for_function(
        f"""([s, n]) => {{ const e = {QUEUE}[0];
             return e && e.status === s && e.attempts === n; }}""",
        arg=[status, attempts],
        timeout=60000,
    )


def forward(page: Page, seconds: float) -> None:
    page.clock.fast_forward(int(seconds * 1000))
    page.wait_for_timeout(300)


def press(page: Page, test_id: str) -> None:
    """With a controlled clock there are no steady animation frames for Playwright's own click to wait for"""
    page.get_by_test_id(test_id).evaluate("el => el.click()")


def revisions(page: Page) -> None:
    page.locator("#tab-revs").evaluate("el => el.click()")


def rebuilds(s: Stand) -> int:
    return s.sql(f"SELECT count(*) FROM audit_logs WHERE target_id='{PART}' AND action='part.rebuild'")[0][0]


def test_lost_connection_is_repeated_by_timer(stand: Stand) -> None:
    a = stand.open(clock=True)
    gate = Gate(a, "drop")
    edit(a, 14)
    expect_status(a, "pending", 1)
    forward(a, 6)
    expect_status(a, "pending", 2)
    assert len(gate.sent) == 2, "one attempt per pause"
    gate.status = None
    forward(a, 11)
    expect_queue(a, 0)
    assert len({key for _, key in gate.sent}) == 1 and len(gate.sent) == 3
    assert (stand.part()["h"], rebuilds(stand)) == (14, 1)
    forward(a, 600)
    assert len(gate.sent) == 3


def test_browser_going_online_sends_at_once_in_order(stand: Stand) -> None:
    a = stand.open(clock=True)
    sent: list[float] = []
    a.on("request", lambda r: sent.append(height(json.loads(r.post_data or "{}"))) if r.url.endswith("/rebuild") else None)
    a.context.set_offline(True)
    edit(a, 14)
    expect_status(a, "pending", 1)
    edit(a, 15)
    expect_queue(a, 2)
    a.wait_for_timeout(300)
    offline_attempts = len(sent)
    a.context.set_offline(False)
    # A machine without any network interface gives the browser no transition to report
    a.evaluate("window.dispatchEvent(new Event('online'))")
    # The first edit is applied; the second was made from the same version, so it is kept for comparison
    expect(a.get_by_test_id("conflict-item")).to_be_visible()
    assert sent[offline_attempts:] == [14, 15] and 15 not in sent[:offline_attempts]
    assert stand.part()["h"] == 14
    assert [(height(e["body"]), e["status"]) for e in stored(a)] == [(15, "needs_resolution")]


def test_server_pause_holds_for_button_online_restart_and_later_edits(stand: Stand) -> None:
    a = stand.open(clock=True)
    gate = Gate(a, 429, **{"Retry-After": "600"})
    edit(a, 14)
    expect_status(a, "pending", 1)
    revisions(a)
    expect(a.get_by_test_id("edit-next")).to_contain_text("Сервер попросил подождать до")
    gate.status = None
    press(a, "edit-resend")
    a.evaluate("window.dispatchEvent(new Event('online'))")
    press(a, "offline-toggle")
    press(a, "offline-toggle")
    forward(a, 300)
    assert len(gate.sent) == 1
    first_key = gate.sent[0][1]

    a = stand.restart(a, clock=True)
    gate = Gate(a, 503)
    edit(a, 15)
    expect_queue(a, 2)
    forward(a, 200)
    assert gate.sent == []
    gate.status = None
    forward(a, 420)
    expect(a.get_by_test_id("conflict-item")).to_be_visible()
    assert [h for h, _ in gate.sent] == [14, 15] and gate.sent[0][1] == first_key
    assert (stand.part()["h"], rebuilds(stand)) == (14, 1)
    assert [height(e["body"]) for e in stored(a)] == [15]


def test_real_rate_limit_answer_sets_the_pause(stand: Stand) -> None:
    a = stand.open()
    try:
        for _ in range(400):
            stand.api("/v1/projects", user="usr_local_admin", role="admin")
        raise AssertionError("the limit was not reached")
    except urllib.error.HTTPError as err:
        assert err.code == 429
        retry_after = int(err.headers["Retry-After"])
    edit(a, 14)
    expect_status(a, "pending", 1)
    entry = stored(a)[0]
    left = (entry["notBefore"] - a.evaluate("Date.now()")) / 1000
    assert "RATE_LIMITED" in entry["lastError"]
    assert max(5, retry_after - 10) - 2 <= left <= max(5, retry_after) + 1


def test_lost_session_is_not_retried_by_anything_but_a_new_session(stand: Stand) -> None:
    a = stand.open(clock=True)
    gate = Gate(a, 401)
    edit(a, 14)
    expect_status(a, "paused_auth")
    gate.status = None
    revisions(a)
    expect(a.get_by_test_id("edit-resend")).to_be_disabled()
    expect(a.get_by_test_id("edit-next")).to_contain_text("после нового входа")
    a.evaluate("window.dispatchEvent(new Event('online'))")
    press(a, "offline-toggle")
    press(a, "offline-toggle")
    forward(a, 420)
    a.reload()
    expect(a.get_by_test_id("volume-value")).to_be_visible()
    forward(a, 420)
    assert len(gate.sent) == 1 and stand.part()["h"] == 10
    assert height(stored(a)[0]["body"]) == 14


def test_reader_sends_no_command_and_the_edit_waits(stand: Stand) -> None:
    a = stand.open(clock=True)
    press(a, "offline-toggle")
    edit(a, 14)
    expect_queue(a, 1)
    commands: list[str] = []
    a.on("request", lambda r: commands.append(r.url) if r.method != "GET" else None)
    role = a.get_by_label("Роль")
    role.select_option("reader")
    press(a, "offline-toggle")
    edit(a, 15)
    expect(a.get_by_role("alert").first).to_contain_text("reader")
    press(a, "new-part-btn")
    press(a, "new-empty-project-btn")
    revisions(a)
    press(a, "edit-resend")
    forward(a, 420)
    assert commands == []
    assert [(height(e["body"]), e["status"], e["attempts"]) for e in stored(a)] == [(14, "pending", 0)]
    role.select_option("admin")
    expect_queue(a, 0)
    assert stand.part()["h"] == 14


def test_queues_of_others_are_invisible_and_untouched(stand: Stand) -> None:
    """OFF-02C on a clean server, without the conflict an earlier check left behind."""
    a = stand.open(clock=True)
    features = stand.api(f"/v1/artifacts/{PART}")["snapshot"]["features"]

    def foreign(name: str, **owner: Any) -> dict[str, Any]:
        return {"id": f"obx-{name}", "idempotencyKey": name, "orgId": "org_local", "userId": "usr_local_admin",
                "projectId": "p", "artifactId": PART, "baseRev": 1, "snapshotVersion": 1, "method": "POST",
                "path": f"/v1/parts/{PART}/rebuild", "body": {"features": features}, "attempts": 0,
                "nextRetryAt": 0, "status": "pending", **owner}

    a.evaluate(
        f"q => localStorage.setItem('{OUTBOX}', JSON.stringify(q))",
        [foreign("user", userId="usr_alice"), foreign("org", orgId="org_beta")],
    )
    a.reload()
    expect(a.get_by_test_id("volume-value")).to_be_visible()
    gate = Gate(a, 500)
    before = stored(a)
    expect_queue(a, 0)
    expect(a.get_by_test_id("conflict-indicator")).to_have_count(0)
    a.evaluate("window.dispatchEvent(new Event('online'))")
    forward(a, 420)
    assert gate.sent == [] and stored(a) == before
    # The own queue works next to them
    gate.status = None
    edit(a, 14)
    a.wait_for_function(f"() => {QUEUE}.length === 2")
    expect_queue(a, 0)
    assert stand.part()["h"] == 14 and stored(a) == before


def test_two_windows_send_an_edit_once(stand: Stand) -> None:
    a = stand.open(clock=True)
    b = a.context.new_page()
    b.set_default_timeout(90000)
    b.clock.install()
    b.goto(stand.url)
    expect(b.get_by_test_id("volume-value")).to_be_visible()
    b.wait_for_load_state("networkidle")
    now = max(a.evaluate("Date.now() / 1000"), b.evaluate("Date.now() / 1000")) + 1
    a.clock.pause_at(now)
    b.clock.pause_at(now)
    gates = [Gate(a, "drop"), Gate(b, "drop")]
    edit(a, 14)
    # Either window may try first, and the one where the edit was made tries at once whatever the other has met
    a.wait_for_function(f"() => {{ const e = {QUEUE}[0]; return e && e.status === 'pending' && e.attempts >= 1; }}", timeout=60000)
    expect_queue(b, 1)
    a.wait_for_timeout(1000)
    refused = sum(len(gate.sent) for gate in gates)
    assert refused in (1, 2)
    for gate in gates:
        gate.status = None
    b.clock.fast_forward(6000)
    a.clock.fast_forward(6000)
    expect_queue(a, 0)
    expect_queue(b, 0)
    a.wait_for_timeout(1000)
    assert sum(len(gate.sent) for gate in gates) == refused + 1, "the delivered edit was sent again"
    assert (stand.part()["h"], rebuilds(stand)) == (14, 1)


# What Firefox does between its processes, made to happen every time and in any engine: the window that gets the
# sending lock still reads the queue as it was before the previous holder wrote to it (SLD-OUTBOX-TWICE).
LATE_STORAGE = """() => {
  const get = Storage.prototype.getItem;
  const request = navigator.locks.request.bind(navigator.locks);
  navigator.locks.request = (name, options, work) => {
    if (!name.startsWith('opensolid-outbox')) return request(name, options, work);
    const old = {};
    for (let i = 0; i < localStorage.length; i++) old[localStorage.key(i)] = get.call(localStorage, localStorage.key(i));
    return request(name, options, (lock) => {
      let looks = 0;
      const names = Object.keys(old), isLate = () => looks < 6;
      const size = Object.getOwnPropertyDescriptor(Storage.prototype, 'length'), key = Storage.prototype.key;
      Object.defineProperty(Storage.prototype, 'length', { configurable: true, get() { return isLate() ? names.length : size.get.call(this); } });
      Storage.prototype.key = function (i) { return isLate() ? (names[i] ?? null) : key.call(this, i); };
      Storage.prototype.getItem = function (key) {
        const late = key.startsWith('opensolid_') && looks < 6;
        if (key === 'opensolid_outbox_stamp') looks++;
        return late ? (old[key] ?? null) : get.call(this, key);
      };
      return Promise.resolve(work(lock)).finally(() => {
        Storage.prototype.getItem = get;
        Storage.prototype.key = key;
        Object.defineProperty(Storage.prototype, 'length', size);
      });
    });
  };
}"""


def test_a_window_that_sees_the_queue_late_does_not_send_it_again(stand: Stand) -> None:
    a = stand.open(clock=True)
    b = a.context.new_page()
    b.set_default_timeout(90000)
    b.clock.install()
    b.goto(stand.url)
    expect(b.get_by_test_id("volume-value")).to_be_visible()
    b.wait_for_load_state("networkidle")
    b.clock.pause_at(max(a.evaluate("Date.now() / 1000"), b.evaluate("Date.now() / 1000")) + 1)
    gate_a, gate_b = Gate(a, "drop"), Gate(b, "drop")
    edit(a, 14)
    expect_status(a, "pending", 1)
    b.evaluate(LATE_STORAGE)
    held: list[Route] = []
    a.unroute("**/rebuild")
    a.route("**/rebuild", held.append)  # A sends and keeps the lock until the request is answered
    gate_b.status = None
    # The clock of both windows stands still; "online" wakes exactly one of them
    a.evaluate("window.dispatchEvent(new Event('online'))")
    for _ in range(100):
        if held:
            break
        a.wait_for_timeout(100)
    assert held
    b.evaluate("window.dispatchEvent(new Event('online'))")  # B asks for the lock while the queue says "sending"
    b.wait_for_timeout(1000)
    held[0].continue_()
    expect_queue(a, 0)
    b.wait_for_timeout(2000)
    assert gate_b.sent == [] and gate_a.sent  # nothing left to send for B
    assert (stand.part()["h"], rebuilds(stand)) == (14, 1)
