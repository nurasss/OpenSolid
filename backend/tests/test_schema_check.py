"""A copy whose structure does not match its migration version is never good, on both databases (SLD-SCHEMA).

PostgreSQL cases need OPS_TEST_PG_URL and postgresql-client, see test_ops_backup.py.
"""

from __future__ import annotations

import hashlib
import os
import signal
import sqlite3
import subprocess
import sys
import tarfile
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import create_engine, inspect, text
from sqlalchemy.engine import make_url
from test_migration_atomic import INTERRUPT, R1, R2, R3, R4, REVISIONS, _python
from test_ops_backup import PG_ADMIN, _fill, _run, needs_pg, new_db, schema_check  # noqa: F401

from app.db.session import Base, create_db_engine

BACKEND = Path(__file__).resolve().parents[1]
KINDS = ["sqlite", pytest.param("pg", marks=needs_pg)]
EXPECTED = schema_check.expected_schemas()
SECRET = "ivan.secret@example.test"


def _migrate(url: str, *command: str) -> None:
    res = _python("import sys; from alembic.config import main; main(argv=['-c', 'alembic.ini', *sys.argv[1:]])",
                  *command, DATABASE_URL=url)
    assert res.returncode == 0, res.stderr


def _sql(url: str, *statements: str) -> None:
    engine = create_engine(url)
    with engine.begin() as conn:
        for statement in statements:
            conn.execute(text(statement))
    engine.dispose()


def _pg_text(url: str, *options: str) -> list[bytes]:
    pg = url.replace("+psycopg", "")
    out = subprocess.run(["pg_dump", *options, "-d", pg], capture_output=True, check=True).stdout
    # pg_dump 17.6+ writes a random \restrict token
    return [x for x in out.splitlines(keepends=True) if not x.startswith((b"\\restrict", b"\\unrestrict"))]


def _read(url: str) -> dict[str, dict[str, str]]:
    if url.startswith("sqlite"):
        conn = sqlite3.connect(url.removeprefix("sqlite:///"))
        try:
            return schema_check.read_sqlite(conn)
        finally:
            conn.close()
    reader = schema_check.PgSchema()
    for item in sys.modules["pg_script"].read_script(_pg_text(url, "--schema-only")):
        reader.feed(item)
    return reader.schema


def _state(url: str) -> Any:
    """Everything stored: the file itself, or a complete dump."""
    if url.startswith("sqlite"):
        return hashlib.sha256(Path(url.removeprefix("sqlite:///")).read_bytes()).hexdigest()
    return _pg_text(url)


@pytest.fixture()
def new_url(request: pytest.FixtureRequest, tmp_path: Path) -> Iterator[Callable[[str], str]]:
    count = iter(range(100))
    used: list[str] = []

    def create(kind: str) -> str:
        if kind == "sqlite":
            return f"sqlite:///{tmp_path / f'{next(count)}.db'}"
        used.append(request.getfixturevalue("new_db")())
        return used[-1]

    yield create
    if used:  # at once, not after the whole module: a disposable server may keep its data in memory
        admin = create_engine(make_url(PG_ADMIN).set(drivername="postgresql+psycopg"), isolation_level="AUTOCOMMIT")
        with admin.connect() as conn:
            for url in used:
                conn.execute(text(f'DROP DATABASE "{make_url(url).database}" WITH (FORCE)'))
        admin.dispose()


# ---------------- The expected structure is the released one ----------------
@pytest.mark.parametrize("kind", KINDS)
def test_expected_schema_equals_migrations_and_models(new_url, kind: str) -> None:
    scripts = [p.stem[:4] for p in sorted((BACKEND / "alembic" / "versions").glob("0*.py"))]
    assert [r[:4] for r in REVISIONS] == scripts, "describe the new migration in SCHEMA_STEPS of ops/schema_check.py"
    url = new_url(kind)
    for command in ("upgrade", "downgrade"):
        for revision in REVISIONS if command == "upgrade" else REVISIONS[-2::-1]:
            _migrate(url, command, revision)
            actual = _read(url)
            assert actual.pop("alembic_version")
            assert actual == EXPECTED[revision], (command, revision)
    by_app = new_url(kind)
    engine = create_db_engine(by_app)
    Base.metadata.create_all(engine)
    engine.dispose()
    assert _read(by_app) == EXPECTED[R4]


# ---------------- Every kind of difference is seen ----------------
@pytest.mark.parametrize("kind", KINDS)
def test_every_missing_table_column_and_index_is_reported(new_url, kind: str) -> None:
    """Nothing is listed by hand: whatever the database lets us drop must be reported by the check."""
    url = new_url(kind)
    _migrate(url, "upgrade", "head")
    engine = create_engine(url)
    dropped: set[str] = set()
    for table in EXPECTED[R4]:
        info = inspect(engine)
        indexes = [str(i["name"]) for i in info.get_indexes(table) if not i["unique"]]
        used = {
            *info.get_pk_constraint(table)["constrained_columns"],
            *(c for f in info.get_foreign_keys(table) for c in f["constrained_columns"]),
            *(c for u in info.get_unique_constraints(table) for c in u["column_names"]),
        }
        columns = [c["name"] for c in info.get_columns(table) if c["name"] not in used]
        _sql(url, *(f"DROP INDEX {i}" for i in indexes), *(f"ALTER TABLE {table} DROP COLUMN {c}" for c in columns))
        dropped |= {f"{table}.{name}" for name in indexes + columns}
    assert len(dropped) > 120
    extra, lacks, other = schema_check._differences(_read(url), EXPECTED[R4], EXPECTED[R4])
    assert (extra, set(lacks), other) == ([], dropped, [])

    clean = new_url(kind)
    _migrate(clean, "upgrade", "head")
    for table in reversed(EXPECTED[R4]):
        _sql(clean, f"DROP TABLE {table}")
        assert table in schema_check._differences(_read(clean), EXPECTED[R4], EXPECTED[R4])[1]
    engine.dispose()


# (table, text in the schema of SQLite, its replacement, statements for PostgreSQL, expected message)
CHANGES = {
    "not_null_added": ("jobs", "worker_id VARCHAR(128)", "worker_id VARCHAR(128) NOT NULL",
                      ["ALTER TABLE jobs ALTER worker_id SET NOT NULL"], "jobs.worker_id (expected VARCHAR(128) NULL)"),
    "nullable": ("artifacts", "title VARCHAR(255) NOT NULL", "title VARCHAR(255)",
                 ["ALTER TABLE artifacts ALTER title DROP NOT NULL"], "artifacts.title (expected VARCHAR(255) NOT NULL)"),
    "type": ("artifacts", "title VARCHAR(255)", "title VARCHAR(16)",
             ["ALTER TABLE artifacts ALTER title TYPE varchar(16)"], "artifacts.title (expected VARCHAR(255) NOT NULL)"),
    "unique_lost": ("revisions", "CONSTRAINT uq_artifact_rev UNIQUE (artifact_id, rev)", "CHECK (rev > 0)",
                    ["ALTER TABLE revisions DROP CONSTRAINT uq_artifact_rev"], "lacks revisions.UNIQUE (artifact_id, rev)"),
    "unnamed_unique_lost": ("users", "UNIQUE (email)", "CHECK (email <> '')",
                            ["ALTER TABLE users DROP CONSTRAINT users_email_key"], "lacks users.UNIQUE (email)"),
    "unique_added": ("comments", "body TEXT NOT NULL", "body TEXT NOT NULL UNIQUE",
                     ["CREATE UNIQUE INDEX manual ON comments (body)"], "already has comments.UNIQUE (body)"),
    "cascade_lost": ("comments", " ON DELETE CASCADE", "",
                     ["ALTER TABLE comments DROP CONSTRAINT comments_artifact_id_fkey",
                      "ALTER TABLE comments ADD FOREIGN KEY (artifact_id) REFERENCES artifacts"],
                     "comments.FOREIGN KEY (artifact_id) REFERENCES artifacts (artifact_id) (expected ON DELETE CASCADE)"),
    "generated_key_lost": ("audit_logs", "id INTEGER NOT NULL", "id BIGINT NOT NULL",
                           ["ALTER TABLE audit_logs ALTER id DROP DEFAULT"], "audit_logs.id (expected INTEGER NOT NULL, generated)"),
    "check_added": ("projects", "name VARCHAR(255) NOT NULL", f"name VARCHAR(255) NOT NULL CHECK (name <> '{SECRET}')",
                    [f"ALTER TABLE projects ADD CONSTRAINT manual CHECK (name <> '{SECRET}')"], "already has projects.C"),
    "column_added": ("projects", "name VARCHAR(255) NOT NULL", f"name VARCHAR(255) NOT NULL, note TEXT DEFAULT '{SECRET}'",
                     [f"ALTER TABLE projects ADD note text DEFAULT '{SECRET}'"], "already has projects.note"),
    "foreign_key_lost": ("jobs", "FOREIGN KEY(operation_id) REFERENCES operations (operation_id) ON DELETE CASCADE",
                         "CHECK (attempts >= 0)", ["ALTER TABLE jobs DROP CONSTRAINT jobs_operation_id_fkey"],
                         "lacks jobs.FOREIGN KEY (operation_id)"),
    "primary_key_lost": ("conflict_contexts", "PRIMARY KEY (conflict_id)", "CHECK (org_id <> '')",
                         ["ALTER TABLE conflict_contexts DROP CONSTRAINT conflict_contexts_pkey"],
                         "lacks conflict_contexts.PRIMARY KEY (conflict_id)"),
}


@pytest.mark.parametrize("kind", KINDS)
@pytest.mark.parametrize("change", CHANGES)
def test_changed_constraints_are_reported(new_url, kind: str, change: str) -> None:
    table, old, new, pg, message = CHANGES[change]
    url = new_url(kind)
    _migrate(url, "upgrade", "head")
    if kind == "pg":
        _sql(url, *pg)
    else:
        with sqlite3.connect(url.removeprefix("sqlite:///")) as conn:
            script = "\n".join(conn.iterdump())
        head, tail = script.split(f"CREATE TABLE {table} (", 1)
        assert old in tail.split(";", 1)[0]
        url = new_url(kind)
        with sqlite3.connect(url.removeprefix("sqlite:///")) as conn:
            conn.executescript(f"{head}CREATE TABLE {table} ({tail.replace(old, new, 1)}")
    problem = schema_check.schema_problem(_read(url), [R4])
    assert problem and message in problem and SECRET not in problem, problem


@pytest.mark.parametrize("kind", KINDS)
def test_index_with_same_name_must_have_same_columns(new_url, kind: str) -> None:
    url = new_url(kind)
    _migrate(url, "upgrade", "head")
    for definition in ("(status)", "(org_id) WHERE rev = 1", "(lower(org_id))"):
        _sql(url, "DROP INDEX ix_revisions_org_id", f"CREATE INDEX ix_revisions_org_id ON revisions {definition}")
        problem = schema_check.schema_problem(_read(url), [R4])
        assert problem and "revisions.ix_revisions_org_id (expected INDEX (org_id))" in problem


# ---------------- Real backup.sh and restore_verify.sh ----------------
class Site:
    """A filled database at the newest version with one good copy."""

    def __init__(self, kind: str, new_url: Callable[[str], str], folder: Path) -> None:
        self.kind, self.new_url, self.folder = kind, new_url, folder
        self.url, self.out = new_url(kind), folder / "bak"
        _migrate(self.url, "upgrade", "head")
        _fill(self.url, folder)
        _sql(self.url, f"UPDATE projects SET description = '{SECRET}'", *(
            ["PRAGMA journal_mode = DELETE"] if kind == "sqlite" else []
        ))
        self.good = self.passes()

    def backup(self) -> tuple[subprocess.CompletedProcess[str], Path]:
        trial = {"BACKUP_TRIAL_DATABASE_URL": self.new_url("pg")} if self.kind == "pg" else {}
        res = _run("backup.sh", DATABASE_URL=self.url, OPENSOLID_DATA_DIR=str(self.folder), BACKUP_DIR=str(self.out), **trial)
        return res, max(self.out.glob("opensolid-backup-*.tar.gz"))

    def verify(self, archive: Path) -> tuple[subprocess.CompletedProcess[str], str]:
        url = self.new_url(self.kind)
        env = {"VERIFY_DATABASE_URL": url} if self.kind == "pg" else {}
        return _run("restore_verify.sh", str(archive), **env), url

    def passes(self) -> Path:
        before = _state(self.url)
        res, archive = self.backup()
        assert res.returncode == 0, res.stderr
        assert self.latest() == archive.resolve() and _state(self.url) == before
        res, _url = self.verify(archive)
        assert res.returncode == 0 and "PASSED" in res.stdout, res.stdout + res.stderr
        return archive

    def fails(self, *messages: str) -> None:
        latest, before = self.latest(), _state(self.url)
        res, archive = self.backup()
        assert res.returncode == 1, res.stdout + res.stderr
        assert self.latest() == latest != archive.resolve() and _state(self.url) == before
        checks = [res, self.verify(archive)[0]]
        if self.kind == "pg":
            checks.append(_run("restore_verify.sh", str(archive)))  # without a server the answer is the same
        for check in checks:
            output = check.stdout + check.stderr
            assert check.returncode == 1 and "PASSED" not in output, output
            assert all(m in check.stderr for m in messages), output
            assert SECRET not in output

    def latest(self) -> Path:
        return (self.out / "latest.tar.gz").resolve()


@pytest.fixture()
def site(new_url, tmp_path: Path) -> Callable[[str], Site]:
    return lambda kind: Site(kind, new_url, tmp_path)


@pytest.mark.parametrize("kind", KINDS)
def test_old_schema_stamped_as_new_does_not_pass(site, kind: str) -> None:
    db = site(kind)
    _migrate(db.url, "downgrade", R1)
    db.passes()
    _migrate(db.url, "stamp", R4)
    _migrate(db.url, "upgrade", "head")  # reports success and changes nothing
    db.fails(f"version is {R4}", "lacks", "artifacts.snapshot_version", "conflict_contexts", "jobs.lease_until")
    _migrate(db.url, "stamp", R1)  # the way out from docs/OPERATIONS.md
    _migrate(db.url, "upgrade", "head")
    db.passes()


@pytest.mark.parametrize("kind", KINDS)
def test_manual_columns_do_not_pass(site, kind: str) -> None:
    db = site(kind)
    _migrate(db.url, "downgrade", R2)
    _sql(db.url, "ALTER TABLE jobs ADD COLUMN worker_id VARCHAR(128)")
    db.fails(f"version is {R2}, but the database already has jobs.worker_id")
    _migrate(db.url, "upgrade", "head")
    _migrate(db.url, "upgrade", "head")
    db.passes()
    _sql(db.url, f"ALTER TABLE artifacts ADD COLUMN manual VARCHAR(64) DEFAULT '{SECRET}'")
    db.fails(f"version is {R4}, but the database already has artifacts.manual")


@pytest.mark.parametrize("kind", KINDS)
def test_missing_conflict_column_does_not_pass(site, kind: str) -> None:
    db = site(kind)
    _sql(db.url, "ALTER TABLE conflict_contexts DROP COLUMN base_snapshot_version")
    db.fails(f"version is {R4}, but the database lacks conflict_contexts.base_snapshot_version")
    if kind == "pg":
        _sql(db.url, "DROP TABLE alembic_version")
        db.fails("no version and its columns match no release", "lacks conflict_contexts.base_snapshot_version")


@pytest.mark.parametrize("kind", KINDS)
def test_missing_audit_column_is_explained(site, kind: str) -> None:
    db = site(kind)
    _sql(db.url, "ALTER TABLE audit_logs DROP COLUMN meta")
    db.fails("lacks audit_logs.meta")


@pytest.mark.parametrize("kind", KINDS)
def test_every_version_passes_is_restored_and_upgraded_twice(site, kind: str) -> None:
    """Also without Alembic, with the table that a newer application adds at start, and with a tuning index."""
    db = site(kind)
    for revision in reversed(REVISIONS):
        _migrate(db.url, "downgrade", revision)
        archive = db.passes()
        if revision not in (R1, R4):
            continue
        if kind == "sqlite":
            restored = db.new_url(kind)
            with tarfile.open(archive) as tar:
                source = tar.extractfile("./opensolid.db")
                assert source
                Path(restored.removeprefix("sqlite:///")).write_bytes(source.read())
        else:
            res, restored = db.verify(archive)
            assert res.returncode == 0
        states = []
        for _ in range(2):
            _migrate(restored, "upgrade", "head")
            states.append(_state(restored))
        assert states[0] == states[1]
        actual = _read(restored)
        assert schema_check.schema_problem(actual, [R4]) is None
    _sql(db.url, "CREATE INDEX manual_speed ON artifacts (title)", "CREATE TABLE manual_notes (id INTEGER)")
    engine = create_db_engine(db.url)
    Base.metadata.create_all(engine)
    engine.dispose()
    res, _archive = db.backup()
    assert res.returncode == 0 and "artifacts.manual_speed, manual_notes" in res.stdout, res.stdout + res.stderr
    _sql(db.url, "DROP TABLE alembic_version")
    db.passes()
    _sql(db.url, "DROP INDEX ix_conflict_contexts_org_id")
    db.fails("no version and its columns match no release")


@needs_pg
@pytest.mark.parametrize("how", ["error", "kill"])
@pytest.mark.parametrize("marker", ["ADD COLUMN lease_until", "CREATE TABLE conflict_contexts", f"SET version_num='{R4}'"])
def test_pg_interrupted_upgrade_changes_nothing(site, marker: str, how: str) -> None:
    db = site("pg")
    _migrate(db.url, "downgrade", R1)
    before = _state(db.url)
    res = _python(INTERRUPT, how, marker, "upgrade", "head", DATABASE_URL=db.url)
    assert res.returncode == (-signal.SIGKILL if how == "kill" else 1), res.stderr
    assert _state(db.url) == before
    db.passes()
    _migrate(db.url, "upgrade", "head")
    after = _state(db.url)
    _migrate(db.url, "upgrade", "head")
    assert _state(db.url) == after
    db.passes()


@needs_pg
def test_pg_partly_applied_migration_is_reported_and_completed(site) -> None:
    """Impossible through Alembic (one transaction), possible when the statements are run by hand."""
    db = site("pg")
    _migrate(db.url, "downgrade", R3)
    _sql(db.url, "CREATE TABLE conflict_contexts (conflict_id VARCHAR(64) PRIMARY KEY REFERENCES conflicts ON DELETE CASCADE,"
         " org_id VARCHAR(64) NOT NULL, project_id VARCHAR(64) NOT NULL, author_id VARCHAR(64) NOT NULL,"
         " base_snapshot_version INTEGER, server_snapshot_version INTEGER NOT NULL)")
    db.fails(f"version is {R3}, but the database already has incomplete table conflict_contexts",
             "lacks conflict_contexts.ix_conflict_contexts_author_id")
    _migrate(db.url, "upgrade", "head")
    db.passes()


def test_check_needs_only_the_standard_library(tmp_path: Path) -> None:
    """Operators run it without the project environment."""
    code = "import sys; sys.path.insert(0, sys.argv[1]); import schema_check; print(len(schema_check.expected_schemas()))"
    env = {k: v for k, v in os.environ.items() if k != "PYTHONPATH"}
    res = subprocess.run([sys.executable, "-I", "-S", "-c", code, str(BACKEND.parent / "ops")],
                         cwd=tmp_path, env=env, capture_output=True, text=True, check=False)
    assert res.stdout.strip() == str(len(REVISIONS)), res.stderr
