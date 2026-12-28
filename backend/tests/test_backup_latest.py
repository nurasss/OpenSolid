"""latest.tar.gz names the last copy proven from the finished archive, whatever runs, fails or stops meanwhile (SLD-BACKUP-LATEST).

PostgreSQL cases need OPS_TEST_PG_URL (an administrator) and postgresql-client, see test_ops_backup.py.
"""

from __future__ import annotations

import os
import shutil
import signal
import sqlite3
import subprocess
import sys
import tarfile
from collections.abc import Iterator
from pathlib import Path

import pytest
from sqlalchemy.engine import make_url
from test_ops_backup import ROOT, _fill, _run, backup_tool, needs_pg
from test_pg_backup_data import Case, _refused, _wait, case, filled  # noqa: F401
from test_schema_check import _sql

# The tool takes file locks and makes links that Windows does not give; these call it without the shell scripts
needs_posix = pytest.mark.skipif(os.name == "nt", reason="written for symbolic links and signals; Windows is covered by test_backup_portable.py")

MARK = "МАРКЕР-5d1e"
# Runs the real tool and stops or spoils one step of it. A stop creates the file `mark` and waits for `mark`.go
DRIVER = """
import os, sys, time
from pathlib import Path
ops, point, mark = sys.argv[1:]
sys.path.insert(0, ops)
import backup_tool as tool
link, write_text, replace, add = os.link, Path.write_text, Path.replace, tool.tarfile.TarFile.add
def pause():
    Path(mark).touch()
    while not Path(mark + ".go").exists():
        time.sleep(0.02)
def my_link(source, target):
    if point == "publish" and str(target).endswith(".tar.gz"):
        pause()
    link(source, target)
    if point == "published" and str(target).endswith(".tar.gz"):
        pause()
def my_write(self, text, *a):
    if point == "sum_fails" and ".sha256" in self.name:
        raise OSError(28, "No space left on device")
    return write_text(self, "0" * 64 + text[64:] if point == "sum_wrong" and ".sha256" in self.name else text, *a)
def my_replace(self, target):
    if point == "latest":
        pause()
    return replace(self, target)
def my_add(self, *a, **k):
    add(self, *a, **k)
    if point == "bit" and k.get("arcname") == ".":
        raw = self.fileobj.fileobj
        raw.flush()
        with open(raw.name, "r+b") as f:
            f.seek(raw.tell() // 2); byte = f.read(1); f.seek(-1, 1); f.write(bytes([byte[0] ^ 1]))
def stop_at(name, before):
    real = getattr(tool, name)
    def run(*a):
        if before:
            pause()
        result = real(*a)
        if not before:
            pause()
        return result
    setattr(tool, name, run)
os.link, Path.write_text, Path.replace, tool.tarfile.TarFile.add = my_link, my_write, my_replace, my_add
if point == "snapshot":
    stop_at("_write_manifest", False)
if point == "check":
    stop_at("check_content", True)
sys.exit(tool.main(["backup"]))
"""


class Site:
    """A SQLite source with one good copy."""

    def __init__(self, data: Path, folder: Path) -> None:
        self.data, self.out, self.mark = folder / "data", folder / "bak", folder / "mark"
        shutil.copytree(data, self.data)
        self.env = {"OPENSOLID_DATA_DIR": str(self.data), "BACKUP_DIR": str(self.out)}

    def backup(self, **env: str) -> subprocess.CompletedProcess[str]:
        return _run("backup.sh", **{**self.env, **env})

    def start(self, point: str = "", **env: str) -> subprocess.Popen[str]:
        base = {k: v for k, v in os.environ.items() if k != "DATABASE_URL"}
        cmd = [sys.executable, "-c", DRIVER, str(ROOT / "ops"), point, str(self.mark)]
        return subprocess.Popen(cmd, env={**base, **self.env, **env}, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)

    def held(self, point: str) -> subprocess.Popen[str]:
        proc = self.start(point)
        _wait(self.mark.exists)
        return proc

    def go(self) -> None:
        Path(f"{self.mark}.go").touch()

    def latest(self) -> str | None:
        link = self.out / "latest.tar.gz"
        return os.readlink(link) if link.is_symlink() else None

    def archives(self) -> list[Path]:
        return sorted(self.out.glob("opensolid-backup-*.tar.gz"))

    def sums_agree(self) -> bool:
        return all(subprocess.run(["sha256sum", "-c", f"{a.name}.sha256"], cwd=self.out, capture_output=True, check=False).returncode == 0
                   for a in self.archives())

    def leftovers(self) -> list[Path]:
        return [*self.out.glob("*.partial"), *self.out.glob(".latest.*")]


@pytest.fixture(scope="module")
def lite_data(tmp_path_factory: pytest.TempPathFactory) -> Path:
    data = tmp_path_factory.mktemp("lite")
    _fill(f"sqlite:///{data / 'opensolid.db'}", data)
    return data


@pytest.fixture()
def site(lite_data: Path, tmp_path: Path) -> Iterator[Site]:
    yield Site(lite_data, tmp_path)


def _end(proc: subprocess.Popen[str]) -> tuple[int, str]:
    out, err = proc.communicate(timeout=60)
    return proc.returncode, out + err


# ---------------- One process at a time ----------------
@needs_posix
def test_simultaneous_backups_both_succeed(site: Site, tmp_path: Path) -> None:
    site.out.mkdir()
    (tmp_path / "alias").symlink_to(site.out)
    for path in (site.out, tmp_path / "alias", tmp_path / "data" / ".." / "bak"):
        pair = [site.start(), site.start(BACKUP_DIR=str(path))]
        assert [_end(p)[0] for p in pair] == [0, 0]
    assert len(site.archives()) == 6 and site.sums_agree() and not site.leftovers()
    assert _run("restore_verify.sh", str(site.out / "latest.tar.gz")).returncode == 0


@needs_posix
def test_older_snapshot_never_replaces_a_newer_one(site: Site) -> None:
    older = site.held("snapshot")
    with sqlite3.connect(site.data / "opensolid.db") as conn:
        conn.execute("UPDATE projects SET name = 'newer'")
    newer = site.start()
    with pytest.raises(subprocess.TimeoutExpired):
        newer.wait(2)
    site.go()
    assert _end(older)[0] == 0 and _end(newer)[0] == 0
    with tarfile.open(site.out / "latest.tar.gz") as tar:
        tar.extractall(site.out / "x", filter="data")
    with sqlite3.connect(site.out / "x" / "opensolid.db") as conn:
        assert conn.execute("SELECT DISTINCT name FROM projects").fetchall() == [("newer",)]


def test_waiting_is_limited_and_ends_with_the_holder(site: Site) -> None:
    assert site.backup().returncode == 0
    before, holder = site.latest(), site.held("check")
    files = sorted(site.out.iterdir())
    res = site.backup(BACKUP_LOCK_TIMEOUT="0")
    assert res.returncode == 2 and "still running" in res.stderr and sorted(site.out.iterdir()) == files
    assert site.backup(BACKUP_DIR=f"{site.out}2", BACKUP_LOCK_TIMEOUT="0").returncode == 0
    assert site.backup(BACKUP_LOCK_TIMEOUT="soon").returncode == 2
    waiter = site.start()
    holder.kill()  # the kernel releases the lock, whatever number the next process gets
    code, output = _end(waiter)
    assert code == 0 and site.latest() != before, output
    holder.communicate()


# ---------------- Names and latest.tar.gz ----------------
@needs_posix
def test_foreign_file_is_never_replaced(site: Site) -> None:
    proc = site.held("publish")
    taken = Path(str(next(site.out.glob("opensolid-backup-*.sha256"))).removesuffix(".sha256"))
    taken.write_bytes(b"foreign")
    site.go()
    assert _end(proc)[0] == 0 and taken.read_bytes() == b"foreign"
    assert site.latest() == taken.name.replace("Z.", "Z_2.")


def test_latest_changed_by_another_program_is_left(site: Site) -> None:
    assert site.backup().returncode == 0
    link = site.out / "latest.tar.gz"
    proc = site.held("check")
    link.unlink()
    link.symlink_to("other.tar.gz")
    site.go()
    code, output = _end(proc)
    assert code == 3 and "changed by another program" in output and site.latest() == "other.tar.gz"
    link.unlink()
    link.write_bytes(b"real file")
    assert site.backup().returncode == 3 and link.read_bytes() == b"real file"


# ---------------- The finished archive is what counts ----------------
@needs_posix
@pytest.mark.parametrize("prior", [True, False])
@pytest.mark.parametrize(("point", "code"), [("bit", 1), ("sum_wrong", 1), ("sum_fails", 2)])
def test_damage_while_writing(site: Site, point: str, code: int, prior: bool) -> None:
    if prior:
        assert site.backup().returncode == 0
    before, count = site.latest(), len(site.archives())
    got, output = _end(site.start(point))
    assert got == code and site.latest() == before and not site.leftovers(), output
    assert len(site.archives()) == count + (code == 1)
    if code == 1:
        assert "does not match" in output
        newest = next(a for a in site.archives() if a.name != before)
        assert _run("restore_verify.sh", str(newest)).returncode == 1


@pytest.mark.parametrize("number", [signal.SIGTERM, signal.SIGINT, getattr(signal, "SIGKILL", 9)])
@pytest.mark.parametrize("point", ["snapshot", "publish", "published", "check", "latest"])
def test_stop_at_any_step(site: Site, point: str, number: signal.Signals) -> None:
    assert site.backup().returncode == 0
    before, proc = site.latest(), site.held(point)
    proc.send_signal(number)
    code, output = _end(proc)
    killed = number == signal.SIGKILL
    assert code == (-number if killed else 128 + number) and "Traceback" not in output
    assert site.latest() == before and site.sums_agree() and (killed or not site.leftovers())
    res = site.backup()
    assert res.returncode == 0 and site.latest() != before, res.stderr
    assert ("unfinished file(s)" in res.stdout) == bool(site.leftovers())  # named, but only the owner deletes them


# ---------------- Messages ----------------
@pytest.mark.parametrize("change", [
    f"UPDATE audit_logs SET meta = CAST(x'{MARK.encode().hex()}FF' AS TEXT)",
    f"UPDATE audit_logs SET action = '{MARK}', meta = '{MARK}'",
    f"UPDATE audit_logs SET org_id = '{MARK}', meta = json_set(meta, '$.byteLength', '{MARK}') WHERE action LIKE 'part.export%'",
    f"UPDATE audit_logs SET org_id = '{MARK}', meta = json_set(meta, '$.sha256', '{MARK}') WHERE action LIKE 'part.export%'",
])
def test_stored_values_are_not_shown(site: Site, change: str) -> None:
    with sqlite3.connect(site.data / "opensolid.db") as conn:
        conn.execute(change)
    res = site.backup()
    assert res.returncode == 1 and site.latest() is None
    check = _run("restore_verify.sh", str(site.archives()[0]))
    assert check.returncode == 1 and MARK not in res.stdout + res.stderr + check.stdout + check.stderr


def test_passwords_leave_the_address() -> None:
    address, env = backup_tool.pg_target("postgresql+psycopg://u:p%40w@h:1/db?password=other%21&sslmode=disable")
    assert address == "postgresql://u@h:1/db?sslmode=disable" and env["PGPASSWORD"] == "other!"
    with pytest.raises(backup_tool.NotDone, match="%40") as error:
        backup_tool.pg_target("postgresql://u:first@second@h/db")
    assert "first" not in str(error.value) and "second" not in str(error.value)


@pytest.mark.parametrize(("state", "archive"), [
    ("22P02", True), ("22012", True), ("23505", True), ("42883", True), ("42P01", True), ("42601", True),
    ("42501", False), ("42704", False), ("42P07", False), ("42710", False), ("22P05", False), ("22021", False),
    ("25006", False), ("53100", False), ("53200", False), ("57014", False), ("57P01", False), ("0A000", False),
    ("58P01", False), ("P0001", False), ("40P01", False), ("XX000", False),
])
def test_only_archive_errors_mean_damage(state: str, archive: bool) -> None:
    assert bool(backup_tool.ARCHIVE_ERROR.fullmatch(state)) == archive


# ---------------- PostgreSQL ----------------
def _function(body: str, language: str = "sql") -> str:
    """An index whose function was changed later: the database works, its copy cannot be restored."""
    make = "CREATE OR REPLACE FUNCTION f(t text) RETURNS int IMMUTABLE LANGUAGE {} AS '{}'"
    return f"{make.format('sql', 'SELECT 1')}; CREATE INDEX c_f ON comments (f(body)); {make.format(language, body)}"


COMMENT = (
    "INSERT INTO comments (comment_id, org_id, artifact_id, rev, author_id, body, created_at)"
    f" VALUES ('m', 'org_local', 'part_plate_01', 1, 'u', E'{MARK}\\npg_restore: from TOC entry 1; 1 1 {MARK} x', now())"
)
GENERATED = (
    "CREATE FUNCTION inner_f(t text) RETURNS text IMMUTABLE LANGUAGE sql AS 'SELECT lower(t)'",
    "CREATE FUNCTION outer_f(t text) RETURNS text IMMUTABLE LANGUAGE plpgsql AS 'BEGIN RETURN inner_f(t); END'",
    "CREATE TABLE g (a text, b text GENERATED ALWAYS AS (outer_f(a)) STORED)", f"INSERT INTO g VALUES ('{MARK}')",
)


@needs_pg
@pytest.mark.parametrize(("damage", "message"), [
    ((COMMENT, _function("SELECT t::int")), "refuses INDEX public c_f with error 22P02"),
    (GENERATED, "refuses TABLE DATA public g with error 42883"),
])
def test_unrestorable_archive_never_becomes_latest(case: Case, damage: tuple[str, ...], message: str) -> None:  # noqa: F811
    assert case.backup().returncode == 0
    _sql(case.url, *damage)
    before = case.latest()
    for env, code, text in ((None, 1, message), ("", 3, "Set BACKUP_TRIAL_DATABASE_URL")):
        res = case.backup(**({} if env is None else {"BACKUP_TRIAL_DATABASE_URL": env}))
        assert res.returncode == code and text in res.stderr and case.latest() == before, res.stderr
        assert MARK not in res.stdout + res.stderr
    res = _run("restore_verify.sh", str(case.newest()), VERIFY_DATABASE_URL=case.server.create())
    assert res.returncode == 1 and message in res.stderr and MARK not in res.stdout + res.stderr


@needs_pg
def test_without_a_trial_restore_nothing_is_published(case: Case) -> None:  # noqa: F811
    _refused(case, 3, "Set BACKUP_TRIAL_DATABASE_URL", BACKUP_TRIAL_DATABASE_URL="")


@needs_pg
def test_trial_failures_that_prove_nothing(case: Case, tmp_path: Path) -> None:  # noqa: F811
    server = case.server
    _sql(case.url, COMMENT)
    other = make_url(server.create())
    server.run(f'DROP DATABASE "{other.database}"')
    server.run(f"CREATE DATABASE \"{other.database}\" ENCODING 'LATIN1' LOCALE 'C' TEMPLATE template0")
    encoding = other.render_as_string(hide_password=False)
    _refused(case, 3, "PostgreSQL error 22P05", BACKUP_TRIAL_DATABASE_URL=encoding)
    role = f"plain_{other.database}"
    server.run(f"CREATE ROLE {role} LOGIN PASSWORD 'plain'")
    try:
        url = make_url(server.create()).set(username=role, password="plain").render_as_string(hide_password=False)
        _refused(case, 3, "PostgreSQL error 42501", BACKUP_TRIAL_DATABASE_URL=url)
        res = _run("restore_verify.sh", str(case.newest()), VERIFY_DATABASE_URL=url)
        assert res.returncode == 3 and "NOT CONFIRMED" in res.stderr, res.stderr
    finally:
        server.run(f"DROP ROLE {role}")
    tools = tmp_path / "bin"
    tools.mkdir()
    (tools / "pg_restore").write_text(f'#!/bin/sh\ncase "$*" in *--single-transaction*) kill -9 $$;; esac\nexec {shutil.which("pg_restore")} "$@"\n')
    (tools / "pg_restore").chmod(0o755)
    _refused(case, 3, "stopped by signal 9", BACKUP_TRIAL_DATABASE_URL=server.create(), PATH=f"{tools}:{os.environ['PATH']}")


@needs_pg
def test_client_messages_are_not_repeated(case: Case, tmp_path: Path) -> None:  # noqa: F811
    tools = tmp_path / "bin"
    tools.mkdir()
    (tools / "pg_dump").write_text(f"#!/bin/sh\necho 'pg_dump: error: query failed: permission denied: {MARK}' >&2\nexit 1\n")
    (tools / "pg_dump").chmod(0o755)
    res = case.backup(PATH=f"{tools}:{os.environ['PATH']}")
    assert res.returncode == 2 and "insufficient rights" in res.stderr and MARK not in res.stderr
    assert case.latest() is None and not list(case.out.iterdir())
