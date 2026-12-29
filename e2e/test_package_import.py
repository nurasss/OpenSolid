"""FMT-03 in the browser: the exported package opens from the button as a copy, and it is the one shown after a restart."""

from __future__ import annotations

from playwright.sync_api import expect
from test_conflict_recovery import Stand, stand

__all__ = ["stand"]
expect.set_options(timeout=60000)


def test_an_exported_project_opens_as_a_copy(stand: Stand, tmp_path) -> None:
    a = stand.open()
    project = a.locator("select.select").first
    before = project.input_value()
    with a.expect_download() as saved:
        a.get_by_role("button", name="Пакет ZIP").click()
    package = tmp_path / "p.zip"
    saved.value.save_as(package)
    a.get_by_test_id("import-package-file").set_input_files(str(package))
    expect(project).not_to_have_value(before)
    copy = project.input_value()
    expect(a.get_by_test_id("volume-value")).to_be_visible()
    a.reload()
    expect(project).to_have_value(copy)

    package.write_bytes(b"not a package")
    a.get_by_test_id("import-package-file").set_input_files(str(package))
    expect(a.locator("body")).to_contain_text("не является пакетом проекта")
    expect(project).to_have_value(copy)
    assert not stand.page_errors and not stand.server_errors
