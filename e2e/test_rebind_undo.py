"""CAD-05 in the browser: a broken support survives a restart, is rebound, the rebind is undone and redone."""

from __future__ import annotations

from playwright.sync_api import Page, expect
from test_conflict_recovery import PART, Stand, stand

__all__ = ["stand"]
expect.set_options(timeout=60000)


def test_a_rebind_is_undone_and_redone(stand: Stand) -> None:
    def blocked() -> bool:
        return stand.api(f"/v1/artifacts/{PART}")["releaseBlocked"]

    def rebind(page: Page) -> None:
        page.get_by_role("button", name="Перепривязать грань").first.click()
        dialog = page.get_by_role("dialog")
        dialog.get_by_role("radio").first.check()
        dialog.get_by_role("button", name="Перепривязать грань").click()
        expect(dialog).to_have_count(0)

    a = stand.open()
    a.get_by_role("button", name="Разделить грань (N01)").click()
    expect(a.get_by_role("dialog")).to_be_visible()
    a.get_by_role("dialog").get_by_role("button", name="Отмена").click()
    assert blocked()

    a = stand.restart(a)
    expect(a.get_by_role("button", name="Перепривязать грань").first).to_be_visible()
    rebind(a)
    undo, redo = a.get_by_test_id("rebind-undo"), a.get_by_test_id("rebind-redo")
    expect(undo).to_be_visible()
    assert not blocked()
    undo.click()
    expect(redo).to_be_visible()
    assert blocked()
    redo.click()
    expect(undo).to_be_visible()
    assert not blocked()

    # Another edit of the part follows: the undo would throw it away, so it is no longer offered
    part = stand.api(f"/v1/artifacts/{PART}")
    part["snapshot"]["features"][0]["parameters"]["distance"] = 11
    stand.api(f"/v1/parts/{PART}/rebuild", {"features": part["snapshot"]["features"]})
    a.reload()
    expect(a.get_by_test_id("volume-value")).to_be_visible()
    expect(undo).to_have_count(0)
    assert not stand.page_errors and not stand.server_errors
