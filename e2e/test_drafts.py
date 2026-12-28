"""LOC-03 and LOC-04 in the browser: unsent work and an unreadable queue outlive the window."""

from __future__ import annotations

from playwright.sync_api import expect
from test_conflict_recovery import OUTBOX, Stand, stand

__all__ = ["stand"]
expect.set_options(timeout=60000)


def test_an_assembly_being_edited_comes_back_after_the_window_is_lost(stand: Stand) -> None:
    a = stand.open()
    a.get_by_test_id("mode-assembly").click()
    a.get_by_test_id("asm-new").click()
    expect(a.get_by_test_id("asm-occurrence")).to_have_count(0)
    for _ in range(3):
        a.get_by_test_id("asm-add-part").select_option(index=1)
        a.get_by_test_id("asm-add").click()
    expect(a.get_by_test_id("asm-occurrence")).to_have_count(3)
    expect(a.get_by_test_id("asm-unsaved")).to_be_visible()
    title = a.evaluate("document.querySelector('[data-testid=asm-occurrence]').dataset.occurrence")

    assembly = a.get_by_test_id("asm-select").input_value()

    b = stand.restart(a)  # nothing was saved: no revision, only the draft
    b.get_by_test_id("mode-assembly").click()
    b.get_by_test_id("asm-select").select_option(assembly)
    expect(b.get_by_test_id("asm-occurrence")).to_have_count(3)
    expect(b.get_by_test_id("asm-unsaved")).to_be_visible()
    assert b.evaluate("document.querySelector('[data-testid=asm-occurrence]').dataset.occurrence") == title
    assert not stand.page_errors and not stand.server_errors


def test_an_unsent_sketch_comes_back_after_the_window_is_lost(stand: Stand) -> None:
    a = stand.open()
    a.get_by_role("button", name="Эскиз", exact=False).first.click()
    a.get_by_role("button", name="Пустой", exact=True).click()
    drawn = a.locator("svg circle")
    before = drawn.count()
    a.get_by_role("button", name="Окружность", exact=True).first.click()
    expect(drawn).not_to_have_count(before)
    kept = drawn.count()

    b = stand.restart(a)
    b.get_by_role("button", name="Эскиз", exact=False).first.click()
    expect(b.locator("svg circle")).to_have_count(kept)
    assert not stand.page_errors


def test_a_damaged_queue_is_shown_and_can_be_saved(stand: Stand) -> None:
    a = stand.open()
    a.evaluate(f"localStorage.setItem('{OUTBOX}', '{{broken')")
    a.reload()
    expect(a.get_by_test_id("volume-value")).to_be_visible()
    a.get_by_test_id("conflict-indicator").click()
    expect(a.get_by_test_id("damaged-records")).to_contain_text(": 1")
    with a.expect_download() as saved:
        a.get_by_test_id("damaged-save").click()
    with open(saved.value.path(), encoding="utf-8") as f:
        assert f.read().count("{broken") == 1
    assert not stand.page_errors


def test_the_status_does_not_call_an_unsaved_assembly_saved(stand: Stand) -> None:
    a = stand.open()
    a.get_by_test_id("mode-assembly").click()
    expect(a.get_by_test_id("save-state")).to_have_attribute("data-unsent", "false")
    a.get_by_test_id("asm-add-part").select_option(index=1)
    a.get_by_test_id("asm-add").click()
    expect(a.get_by_test_id("asm-unsaved")).to_be_visible()
    state = a.get_by_test_id("save-state")
    expect(state).to_have_attribute("data-unsent", "true")
    expect(state).not_to_contain_text("Сохранено")
    a.get_by_test_id("asm-discard").click()
    expect(state).to_have_attribute("data-unsent", "false")


def test_add_waits_while_a_new_assembly_is_being_made(stand: Stand) -> None:
    a = stand.open()
    a.get_by_test_id("mode-assembly").click()
    rows = a.get_by_test_id("asm-occurrence")
    expect(rows.first).to_be_visible()
    before = rows.count()
    held = []
    a.route("**/artifacts", lambda route: held.append(route) if route.request.method == "POST" else route.continue_())
    a.get_by_test_id("asm-new").click()
    expect(a.get_by_test_id("asm-add")).to_be_disabled()
    assert rows.count() == before
    a.wait_for_timeout(200)
    held[0].continue_()
    expect(rows).to_have_count(0)
    expect(a.get_by_test_id("asm-add")).to_be_enabled()
    assert not stand.page_errors


def test_a_queued_edit_that_local_storage_lost_comes_back(stand: Stand) -> None:
    a = stand.open()
    a.get_by_test_id("offline-toggle").click()
    a.get_by_test_id("cmd-input").fill("height 14")
    a.get_by_test_id("cmd-input").press("Enter")
    expect(a.get_by_test_id("outbox-count")).to_contain_text(": 1")
    a.wait_for_timeout(300)  # the copy is committed within milliseconds
    # What a crash does to a desktop web view: localStorage had not reached the disk
    a.evaluate(f"localStorage.removeItem('{OUTBOX}')")
    a.reload()
    expect(a.get_by_test_id("outbox-count")).to_contain_text(": 1")
    assert not stand.page_errors
