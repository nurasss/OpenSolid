"""SLD-UI-REST: nothing of the interface is in English when the language is Russian or Kazakh."""

from __future__ import annotations

import re

import pytest
from playwright.sync_api import Page, expect
from test_conflict_recovery import Stand, stand

__all__ = ["stand"]
expect.set_options(timeout=60000)

# Names, units, file formats, identifiers and requirement codes are the same in every language
NOT_WORDS = {
    "opensolid", "step", "stp", "stl", "dxf", "pdf", "json", "zip", "mm", "cm", "inch", "kg", "deg", "rz", "rx", "ry",
    "toporef", "artifactid", "featureid", "parentids", "sketchid", "resultbodyid", "rev", "dof", "bom", "ctrl", "enter",
    "sld", "asm", "sec", "ops", "api", "ru", "kk", "en", "usr", "org", "proj", "part", "occ", "mate", "plate", "idem",
    "lww", "sync", "pkg", "nuras", "labs", "ok", "os",
    "english",  # the language is named in itself
    "wave", "demo", "pinned",  # names of the seeded project and part
    "rect", "extrude", "cut", "confirm", "height", "split",  # what is typed into the command line
}
SCREEN = """() => {
  const out = [];
  const seen = (e) => e.closest('[hidden]') === null && getComputedStyle(e).display !== 'none';
  const walk = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT);
  for (let n; (n = walk.nextNode()); ) {
    const e = n.parentElement;
    // Values: identifiers, hashes, names given by users, and the server's own details behind a disclosure
    if (e.closest('.os-mono, code, pre, script, style, details, [data-user-text]') || !seen(e)) continue;
    out.push(n.textContent);
  }
  for (const e of document.querySelectorAll('[aria-label], [title], [placeholder], [alt]'))
    for (const a of ['aria-label', 'title', 'placeholder', 'alt']) if (e.hasAttribute(a)) out.push(e.getAttribute(a));
  out.push(document.title);
  return out;
}"""


def english(page: Page) -> set[str]:
    found: set[str] = set()
    for text in page.evaluate(SCREEN):
        # identifiers such as part_plate_01, idem-123 or SLD-F06 are not words
        cleaned = re.sub(r"\S+:face:\w+|\b\w*[_\d]\w*(?:[-.]\w+)*\b", " ", text)
        for word in re.findall(r"[A-Za-z]{2,}", cleaned):
            if word.lower() not in NOT_WORDS:
                found.add(f"{word} <- {text.strip()[:60]}")
    return found


def walk(page: Page) -> set[str]:
    found = english(page)
    for mode in ("sketch", "section", "assembly", "solid"):
        page.get_by_test_id(f"mode-{mode}").click()
        page.wait_for_load_state("networkidle")
        found |= english(page)
    tabs = page.locator(".os-tabs [role=tab]")
    for i in range(tabs.count()):
        tabs.nth(i).click()
        page.wait_for_load_state("networkidle")
        found |= english(page)
    return found


@pytest.mark.parametrize("language", ["ru", "kk"])
def test_no_english_words_on_the_screen(stand: Stand, language: str) -> None:
    a = stand.open()
    a.get_by_test_id("language").select_option(language)
    found = walk(a)
    # A refusal of the server is explained in the chosen language too
    a.route("**/rebuild", lambda route: route.fulfill(status=422, body='{"status":422,"code":"GEOMETRY_INVALID","detail":"The body is not a valid solid.","allowedAction":"Change the value."}'))
    a.locator(".os-tabs [role=tab]").first.click()
    a.locator("#feat-height-inp").fill("14")
    a.locator("#feat-height-inp ~ button.btn-primary").click()
    expect(a.get_by_role("alert").first).to_contain_text("GEOMETRY_INVALID")
    found |= english(a)
    assert not found, "\n".join(sorted(found))
    assert not stand.page_errors
