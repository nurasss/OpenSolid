"""An archive that PostgreSQL cannot restore, or that cannot take new rows, never becomes latest.tar.gz (SLD-PG-BACKUP).

PostgreSQL cases need OPS_TEST_PG_URL (an administrator) and postgresql-client, see test_ops_backup.py.
"""

from __future__ import annotations

import os
import shutil
import signal
import subprocess
import sys
import tarfile
import time
import uuid
from collections.abc import Callable, Iterator
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url
from test_ops_backup import PG_ADMIN, ROOT, _fill, _run, needs_pg, schema_check
from test_schema_check import _sql, _state

from app import main as app_main
from app.db import session as db_sess

pg_data_check = sys.modules["pg_data_check"]
pg_script = sys.modules["pg_script"]
SECRET = "ivan.secret@example.test"
SEQ = "audit_logs_id_seq"
ORPHAN = (
    "SET LOCAL session_replication_role = replica",
    "INSERT INTO comments (comment_id, org_id, artifact_id, rev, author_id, body, created_at)"
    f" VALUES ('c1', 'org_local', '{SECRET}', 1, 'u', '{SECRET}', now())",
)


def _advance(sequence: str, table: str) -> str:
    """The repair of docs/OPERATIONS.md: never moves a counter back, does nothing if it is not behind."""
    return f"SELECT setval('{sequence}', max(id), true) FROM {table} HAVING max(id) >= (SELECT last_value FROM {sequence})"


# ---------------- Counters: meaning of the numbers, no server ----------------
def _table(sequence: str, state: str, ids: list[int], kind: str = "integer", owned: str = "audit_logs.id") -> list[bytes]:
    owner = f"-- Name: s; Type: SEQUENCE OWNED BY; Schema: public; Owner: o\nALTER SEQUENCE public.s OWNED BY public.{owned};\n"
    return (
        "-- Name: audit_logs; Type: TABLE; Schema: public; Owner: o\n"
        f"CREATE TABLE public.audit_logs (\n    id {kind} NOT NULL,\n    org_id text\n);\n"
        f"-- Name: s; Type: SEQUENCE; Schema: public; Owner: o\nCREATE SEQUENCE public.s\n{sequence};\n"
        f"{owner if owned else ''}"
        "-- Name: audit_logs id; Type: DEFAULT; Schema: public; Owner: o\n"
        "ALTER TABLE ONLY public.audit_logs ALTER COLUMN id SET DEFAULT nextval('public.s'::regclass);\n"
        "-- Name: audit_logs k; Type: CONSTRAINT; Schema: public; Owner: o\n"
        "ALTER TABLE ONLY public.audit_logs\n    ADD CONSTRAINT k PRIMARY KEY (id);\n"
    ).encode().splitlines(keepends=True) + [state.encode(), *(f"{i}\tx\n".encode() for i in ids)]


def _judge(sequence: str, state: str, ids: list[int], **options: str) -> tuple[str, str]:
    *structure, last = _table(sequence, state, [], **options)
    data = pg_data_check.read_structure(structure)
    data.copy(("public", "audit_logs"), ["id", "org_id"])
    for i in ids:
        data.row(f"{i}\tx\n".encode())
    if last:
        for statement in pg_script.read_script([f"SELECT pg_catalog.setval('public.s', {last.decode()});\n".encode()]):
            data.other(statement)
    assert not data.unproven and not list(data.key_problems())
    problems, notes = data.counter_problems()
    data.close()
    return "; ".join(problems), "; ".join(notes)


UP = "    AS integer\n    START WITH 1\n    INCREMENT BY 1\n    NO MINVALUE\n    NO MAXVALUE\n    CACHE 1"
DOWN = UP.replace("INCREMENT BY 1", "INCREMENT BY -1").replace("START WITH 1", "START WITH -1")


def _up(old: str, new: str) -> str:
    assert old in UP
    return UP.replace(old, new)


@pytest.mark.parametrize(("sequence", "state", "ids", "problem", "remark"), [
    (UP, "3, true", [1, 2, 3], "", ""),
    (UP, "900, true", [1, 7, 500], "", ""),  # gaps and a counter far ahead are normal
    (UP, "1, false", [], "", ""),  # new sequence, empty table
    (UP, "", [], "", ""),
    (UP, "", [1], "behind", ""),
    (UP, "3, false", [1, 2], "", ""),
    (UP, "3, false", [1, 2, 3], "behind", ""),  # is_called = false: 3 is given out next
    (UP, "2, true", [1, 2, 3], "behind", ""),
    (UP, "2, true", [1, 2, 700], "behind", ""),
    (UP, "2147483647, true", [1], "exhausted", ""),
    (UP, "2147483646, true", [1], "numbers left: 1, needed: 2", ""),  # the second write would fail
    (UP, "2147483645, true", [1], "", "numbers left: 2"),
    (_up("    AS integer\n", ""), "2147483647, true", [1], "exhausted", ""),  # bigint sequence, integer column
    (_up("NO MAXVALUE", "MAXVALUE 10"), "10, true", [], "exhausted", ""),
    (_up("NO MAXVALUE", "MAXVALUE 10"), "10, false", [], "numbers left: 1, needed: 2", ""),
    (_up("NO MAXVALUE", "MAXVALUE 10"), "9, false", [], "", "numbers left: 2"),
    (_up("NO MAXVALUE", "MAXVALUE 5000") + "\n    CYCLE", "5000, true", [4000], "behind", ""),
    (_up("NO MAXVALUE", "MAXVALUE 5000") + "\n    CYCLE", "5000, true", [], "", ""),
    (_up("INCREMENT BY 1", "INCREMENT BY 2"), "5, true", [1, 3, 5, 6, 8], "", ""),  # even numbers belong to another writer
    (_up("INCREMENT BY 1", "INCREMENT BY 2"), "5, true", [1, 9], "behind", ""),
    (_up("INCREMENT BY 1", "INCREMENT BY 10"), "2147483640, true", [], "exhausted", ""),
    (DOWN, "-3, true", [-1, -2, -3, 40], "", ""),
    (DOWN, "-3, true", [-9], "behind", ""),
    (DOWN, "-2147483648, true", [], "exhausted", ""),
])
def test_counter_arithmetic(sequence: str, state: str, ids: list[int], problem: str, remark: str) -> None:
    problems, notes = _judge(sequence, state, ids)
    assert (problem in problems) if problem else not problems, problems
    assert (remark in notes) if remark else not notes, notes


def test_keys_are_compared_as_whole_values_in_any_column_order() -> None:
    structure = (
        "-- Name: e; Type: TABLE; Schema: public; Owner: o\nCREATE TABLE public.e (\n    a integer,\n    b text\n);\n"
        "-- Name: e u; Type: CONSTRAINT; Schema: public; Owner: o\nALTER TABLE ONLY public.e\n    ADD CONSTRAINT u UNIQUE (a, b);\n"
    )
    data = pg_data_check.read_structure(structure.encode().splitlines(keepends=True))
    data.copy(("public", "e"), ["b", "a"])
    for row in (b"x\t1\n", b"x\t1\n", b"\\N\t1\n", b"\\N\t1\n", b"x\\t1\t1\n"):
        data.row(row)
    assert list(data.key_problems()) == ["e (a, b): 1 row(s) repeat a UNIQUE value"]


def test_counter_ownership() -> None:
    assert "belongs to revisions (id)" in _judge(UP, "50, true", [1], owned="revisions.id")[0]
    assert _judge(UP, "50, true", [1], owned="") == ("", "s is not owned by audit_logs.id")
    assert not _judge(_up("    AS integer\n", ""), "2147483647, true", [1], kind="bigint")[0]


def test_every_automatic_number_of_the_models_is_covered() -> None:
    models = {(t.name, c.name) for t in db_sess.Base.metadata.sorted_tables for c in t.columns
              if c.primary_key and c.autoincrement is True}
    assert set(schema_check.generated_columns()) == models and len(models) == 6


# ---------------- PostgreSQL ----------------
class Server:
    """Databases cloned from one filled source, dropped after each test."""

    def __init__(self) -> None:
        self.url = make_url(PG_ADMIN).set(drivername="postgresql+psycopg")
        self.admin = create_engine(self.url, isolation_level="AUTOCOMMIT")
        self.names: list[str] = []

    def run(self, statement: str) -> list[tuple[object, ...]]:
        with self.admin.connect() as conn:
            result = conn.execute(text(statement))
            return [tuple(r) for r in result] if result.returns_rows else []

    def create(self, template: str = "") -> str:
        name = f"ops_data_{uuid.uuid4().hex[:8]}"
        self.names.append(name)
        self.run(f'CREATE DATABASE "{name}"' + (f' TEMPLATE "{make_url(template).database}"' if template else ""))
        return self.url.set(database=name).render_as_string(hide_password=False)

    def drop(self, keep: int = 0) -> None:
        while len(self.names) > keep:
            self.run(f'DROP DATABASE IF EXISTS "{self.names.pop()}" WITH (FORCE)')


@pytest.fixture(scope="module")
def filled(tmp_path_factory: pytest.TempPathFactory) -> Iterator[tuple[Server, str, Path]]:
    server, data = Server(), tmp_path_factory.mktemp("pgdata")
    url = server.create()
    _fill(url, data)
    db_sess.engine.dispose()
    yield server, url, data
    server.drop()
    server.admin.dispose()


class Case:
    def __init__(self, server: Server, template: str, data: Path, out: Path) -> None:
        self.server, self.url, self.data, self.out = server, server.create(template), data, out
        self.env = {"DATABASE_URL": self.url, "OPENSOLID_DATA_DIR": str(data), "BACKUP_DIR": str(out)}

    def backup(self, **env: str) -> subprocess.CompletedProcess[str]:
        """With a new trial database, unless the test sets its own or "" for none."""
        env.setdefault("BACKUP_TRIAL_DATABASE_URL", self.server.create())
        return _run("backup.sh", **{**self.env, **env})

    def latest(self) -> tuple[str, bytes] | None:
        link = self.out / "latest.tar.gz"
        return (os.readlink(link), link.read_bytes()) if link.is_symlink() else None

    def newest(self) -> Path:
        return max(self.out.glob("opensolid-backup-*.tar.gz"))


@pytest.fixture()
def case(filled, tmp_path: Path) -> Iterator[Case]:
    server, template, data = filled
    yield Case(server, template, data, tmp_path / "bak")
    server.drop(keep=1)


def _refused(case: Case, code: int, message: str, **env: str) -> Path:
    """The archive is kept, latest.tar.gz and the source are as before. Tried with and without a previous copy."""
    before, source = case.latest(), _state(case.url)
    for expected in (before, None):
        if expected is None:
            (case.out / "latest.tar.gz").unlink(missing_ok=True)
        known = set(case.out.glob("opensolid-backup-*.tar.gz"))
        res = case.backup(**env)
        assert res.returncode == code and message in res.stderr, res.stdout + res.stderr
        assert "latest.tar.gz left unchanged" in res.stderr and "PASSED" not in res.stdout
        assert case.latest() == expected and case.newest() not in known
        assert SECRET not in res.stdout + res.stderr and "synthetic" not in res.stdout + res.stderr
    assert _state(case.url) == source
    return case.newest()


UNUSED_INDEX = "UPDATE pg_index SET indisready = {} WHERE indexrelid = 'comments_pkey'::regclass"
REPEATED = (
    "INSERT INTO comments (comment_id, org_id, artifact_id, rev, author_id, body, created_at)"
    f" SELECT 'c1', 'org_local', 'part_plate_01', 1, 'u', '{SECRET}', now() FROM generate_series(1, 2)"
)
# damage, message, repair as in docs/OPERATIONS.md
FAULTS: dict[str, tuple[tuple[str, ...], str, tuple[str, ...]]] = {
    "behind": ((f"SELECT setval('{SEQ}', 1, false)",), f"{SEQ} of audit_logs.id is behind", (_advance(SEQ, "audit_logs"),)),
    "exhausted": ((f"ALTER SEQUENCE {SEQ} MAXVALUE 1000", f"SELECT setval('{SEQ}', 1000)"),
                  f"{SEQ} of audit_logs.id is exhausted", (f"ALTER SEQUENCE {SEQ} NO MAXVALUE", _advance(SEQ, "audit_logs"))),
    "one_left": ((f"ALTER SEQUENCE {SEQ} MAXVALUE 1000", f"SELECT setval('{SEQ}', 999)"),
                 f"{SEQ} of audit_logs.id is almost exhausted, numbers left: 1, needed: 2",
                 (f"ALTER SEQUENCE {SEQ} NO MAXVALUE", _advance(SEQ, "audit_logs"))),
    "cycle": ((f"ALTER SEQUENCE {SEQ} MAXVALUE 1000 CYCLE", f"SELECT setval('{SEQ}', 999)"),
              f"{SEQ} of audit_logs.id has CYCLE and will come back to",
              (f"ALTER SEQUENCE {SEQ} NO CYCLE NO MAXVALUE", _advance(SEQ, "audit_logs"))),
    "other_owner_and_behind": ((f"ALTER SEQUENCE {SEQ} OWNED BY memberships.id", f"SELECT setval('{SEQ}', 1, false)"),
                               f"{SEQ} of audit_logs.id is behind",
                               (f"ALTER SEQUENCE {SEQ} OWNED BY audit_logs.id", _advance(SEQ, "audit_logs"))),
    "other_table": (("ALTER TABLE audit_logs ALTER id SET DEFAULT nextval('memberships_id_seq')",),
                    "audit_logs.id takes numbers from memberships_id_seq, which belongs to memberships (id)",
                    (f"ALTER TABLE audit_logs ALTER id SET DEFAULT nextval('{SEQ}')", _advance(SEQ, "audit_logs"))),
    "revisions_behind": (("SELECT setval('revisions_id_seq', 1, false)",), "revisions_id_seq of revisions.id is behind",
                         (_advance("revisions_id_seq", "revisions"),)),
    "orphan": (ORPHAN, "1 value(s) absent from artifacts (artifact_id), constraint comments_artifact_id_fkey",
               ("DELETE FROM comments WHERE comment_id = 'c1'",)),
    "orphan_and_counter": ((*ORPHAN, "SELECT setval('revisions_id_seq', 1, false)"), "Also counters: revisions_id_seq",
                           ("DELETE FROM comments WHERE comment_id = 'c1'", _advance("revisions_id_seq", "revisions"))),
    "orphan_in_other_table": (
        ("CREATE TABLE extra (id int PRIMARY KEY, up int REFERENCES extra)", "SET LOCAL session_replication_role = replica",
         "INSERT INTO extra VALUES (1, 1), (2, 9), (3, NULL)"), "extra (up): 1 value(s) absent from extra (id)",
        ("DELETE FROM extra WHERE id = 2",)),
    "repeated_key": ((UNUSED_INDEX.format("false"), REPEATED, UNUSED_INDEX.format("true")),  # a damaged index allows this
                     "comments (comment_id): 1 row(s) repeat a PRIMARY KEY value",
                     (f"DELETE FROM comments WHERE body = '{SECRET}'", "REINDEX TABLE comments")),
}


@needs_pg
@pytest.mark.parametrize("fault", FAULTS)
def test_faulty_source_never_replaces_latest(case: Case, fault: str) -> None:
    assert case.backup().returncode == 0
    statements, message, repair = FAULTS[fault]
    _sql(case.url, *statements)
    archive = _refused(case, 1, message)
    for env in ({}, {"VERIFY_DATABASE_URL": case.server.create()}):
        res = _run("restore_verify.sh", str(archive), **env)
        assert res.returncode == 1 and message in res.stderr and "PASSED" not in res.stdout, res.stdout + res.stderr
    _sql(case.url, *repair)
    res = case.backup(BACKUP_TRIAL_DATABASE_URL=case.server.create())
    assert res.returncode == 0 and case.latest(), res.stderr


@needs_pg
def test_what_reading_cannot_decide_needs_a_trial_restore(case: Case) -> None:
    assert case.backup().returncode == 0
    _sql(case.url, "CREATE TABLE extra (a int CHECK (a > 0), b text)", "CREATE UNIQUE INDEX partial ON extra (b) WHERE a > 5")
    message = "cannot prove that this can be restored: constraint of extra, unique index partial"
    _refused(case, 3, message, BACKUP_TRIAL_DATABASE_URL="")
    res = case.backup(BACKUP_TRIAL_DATABASE_URL=case.server.create())
    assert res.returncode == 0 and "live restore OK" in res.stdout and case.latest(), res.stderr


@needs_pg
def test_ordinary_foreign_objects_do_not_block(case: Case) -> None:
    _sql(case.url, 'CREATE SCHEMA "Other s"', 'CREATE TABLE "Other s"."T ""q" ("I d" bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY, n numeric)',
         'INSERT INTO "Other s"."T ""q" (n) VALUES (1.0), (1.00)',
         'CREATE TABLE extra (r bigint REFERENCES "Other s"."T ""q", a text, b text, UNIQUE (a, b))',
         "INSERT INTO extra VALUES (1, E'a\\tb', 'c'), (2, 'a', E'b\\tc'), (NULL, NULL, 'c'), (2, NULL, 'c')",
         "CREATE FUNCTION f() RETURNS void LANGUAGE sql AS $$\nSELECT pg_catalog.setval('public.audit_logs_id_seq', 1, true);\n$$")
    res = case.backup()
    assert res.returncode == 0, res.stderr
    res = _run("restore_verify.sh", str(case.newest()), VERIFY_DATABASE_URL=case.server.create())
    assert res.returncode == 0 and "PASSED" in res.stdout, res.stdout + res.stderr


HEALTHY = {
    "as_is": (),
    "gaps": (f"SELECT setval('{SEQ}', 70000)", "SELECT nextval('revisions_id_seq') FROM generate_series(1, 5)"),
    "identity": ("ALTER TABLE audit_logs ALTER id DROP DEFAULT", f"DROP SEQUENCE {SEQ}",
                 "ALTER TABLE audit_logs ALTER id ADD GENERATED BY DEFAULT AS IDENTITY (START WITH 500)"),
    "unowned": (f"ALTER SEQUENCE {SEQ} OWNED BY NONE",),
    "other_owner": (f"ALTER SEQUENCE {SEQ} OWNED BY memberships.id",),
}


@needs_pg
@pytest.mark.parametrize("healthy", HEALTHY)
def test_healthy_copy_is_restored_and_takes_new_rows(case: Case, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, healthy: str) -> None:
    """History and audit are there; external_id_mappings is empty with a new sequence."""
    _sql(case.url, *HEALTHY[healthy])
    source, trial = _state(case.url), case.server.create()
    res = case.backup(BACKUP_TRIAL_DATABASE_URL=trial)
    assert res.returncode == 0 and "live restore OK" in res.stdout, res.stdout + res.stderr
    assert ("is not owned by" in res.stdout) == (healthy == "unowned")
    assert ("but belongs to memberships (id)" in res.stdout) == (healthy == "other_owner")
    restored = case.server.create()
    res = _run("restore_verify.sh", VERIFY_DATABASE_URL=restored, BACKUP_DIR=str(case.out))
    assert res.returncode == 0 and "PASSED" in res.stdout, res.stdout + res.stderr
    assert _state(case.url) == source == _state(restored)

    with tarfile.open(case.newest()) as tar:
        tar.extractall(tmp_path / "data", filter="data")
    counts = "SELECT (SELECT count(*) FROM comments), (SELECT count(*) FROM revisions), (SELECT count(*) FROM audit_logs)"
    previous = db_sess.engine.url.render_as_string(hide_password=False)
    monkeypatch.setenv("OPENSOLID_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("OPENSOLID_AUTO_SEED", "false")
    monkeypatch.setenv("OPENSOLID_LOCAL_MODE", "true")
    db_sess.configure_database(restored)
    app_main._PART_CACHES.clear()
    try:
        with db_sess.SessionLocal() as db:
            before = tuple(db.execute(text(counts)).one())
        head = {"X-Org-Id": "org_local", "X-User-Id": "usr_local_admin", "X-User-Role": "admin"}
        with TestClient(app_main.app, raise_server_exceptions=False) as client:
            part = client.get("/v1/artifacts/part_plate_01", headers=head)
            assert part.status_code == 200, part.text
            sent = [
                client.post("/v1/artifacts/part_plate_01/comments", json={"body": "after restore"}, headers=head),
                client.post("/v1/artifacts/part_plate_01/revisions", json={"snapshot": part.json()["snapshot"]},
                            headers={**head, "If-Match": f'"{part.json()["currentRev"]}"', "Idempotency-Key": "after"}),
                client.post("/v1/parts/part_plate_01/export/step", headers=head),
            ]
        assert [r.status_code for r in sent] == [201, 201, 200], [r.text[:200] for r in sent[:2]]
        with db_sess.SessionLocal() as db:
            after = tuple(db.execute(text(counts)).one())
    finally:
        db_sess.engine.dispose()
        db_sess.configure_database(previous)
    assert after[0] == before[0] + 1 and after[1] == before[1] + 1 and after[2] >= before[2] + 3


EXT = "external_id_mappings_id_seq"  # its table is empty
NEXT_TWO = {
    "new": ((), [1, 2]),
    "two_left": ((f"SELECT setval('{EXT}', 2147483645)",), [2147483646, 2147483647]),
    "cycle_free": ((f"ALTER SEQUENCE {EXT} MAXVALUE 5000 CYCLE", f"SELECT setval('{EXT}', 4999)"), [5000, 1]),
    "negative": ((f"ALTER SEQUENCE {EXT} INCREMENT BY -1 MINVALUE -5000 MAXVALUE -1 START WITH -1 RESTART",), [-1, -2]),
    "other_owner": ((f"ALTER SEQUENCE {EXT} OWNED BY memberships.id",), [1, 2]),
}


@needs_pg
@pytest.mark.parametrize("state", NEXT_TWO)
def test_two_writes_after_restore(case: Case, state: str) -> None:
    statements, numbers = NEXT_TWO[state]
    _sql(case.url, *statements)
    res = case.backup()
    assert res.returncode == 0 and case.latest(), res.stdout + res.stderr
    restored = case.server.create()
    res = _run("restore_verify.sh", str(case.newest()), VERIFY_DATABASE_URL=restored)
    assert res.returncode == 0 and _state(restored) == _state(case.url), res.stdout + res.stderr
    engine = create_engine(restored)
    try:
        with engine.begin() as conn:
            given = [conn.execute(text(
                "INSERT INTO external_id_mappings (org_id, external_app, external_id, internal_artifact_id, created_at)"
                f" VALUES ('org_local', 'app', 'e{i}', 'part_plate_01', now()) RETURNING id")).scalar_one() for i in range(2)]
    finally:
        engine.dispose()
    assert given == numbers


@needs_pg
def test_impossible_trial_restore_is_not_success(case: Case) -> None:
    assert case.backup().returncode == 0
    used = case.server.create()
    _sql(used, "CREATE TABLE mine (id int)")
    content = _state(used)
    _refused(case, 3, "BACKUP_TRIAL_DATABASE_URL is not empty", BACKUP_TRIAL_DATABASE_URL=used)
    assert _state(used) == content
    _refused(case, 3, "not empty", BACKUP_TRIAL_DATABASE_URL=case.url)  # the source itself by mistake
    absent = make_url(used).set(database="ops_absent").render_as_string(hide_password=False)
    _refused(case, 3, "BACKUP_TRIAL_DATABASE_URL is not available", BACKUP_TRIAL_DATABASE_URL=absent)
    refusing = case.server.create()
    _sql(refusing, f'ALTER DATABASE "{make_url(refusing).database}" SET default_transaction_read_only = on')
    _refused(case, 3, "PostgreSQL error 25006", BACKUP_TRIAL_DATABASE_URL=refusing)


SLOW = (  # not a table, so the database still counts as empty
    "CREATE FUNCTION public.slow() RETURNS event_trigger LANGUAGE plpgsql AS $$ BEGIN PERFORM pg_sleep(60); END $$",
    "CREATE EVENT TRIGGER slow ON ddl_command_start EXECUTE FUNCTION public.slow()",
)


def _wait(ready: Callable[[], object]) -> None:
    for _ in range(300):
        if ready():
            return
        time.sleep(0.1)
    raise AssertionError("the expected state was not reached")


def _start(case: Case, **env: str) -> subprocess.Popen[str]:
    return subprocess.Popen(
        ["bash", str(ROOT / "ops" / "backup.sh")], env={"PYTHON": sys.executable, **os.environ, **case.env, **env},
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
    )


def _slow_trial(case: Case, tmp_path: Path) -> tuple[subprocess.Popen[str], str]:
    trial = case.server.create()
    _sql(trial, *SLOW)
    (tmp_path / "tmp").mkdir(exist_ok=True)
    proc = _start(case, BACKUP_TRIAL_DATABASE_URL=trial, TMPDIR=str(tmp_path / "tmp"))
    active = f"FROM pg_stat_activity WHERE datname = '{make_url(trial).database}' AND application_name = 'pg_restore'"
    _wait(lambda: case.server.run(f"SELECT 1 {active} AND wait_event = 'PgSleep'"))
    return proc, active


@needs_pg
def test_server_lost_during_trial_restore(case: Case, tmp_path: Path) -> None:
    assert case.backup().returncode == 0
    before = case.latest()
    proc, active = _slow_trial(case, tmp_path)
    case.server.run(f"SELECT pg_terminate_backend(pid) {active}")
    _out, err = proc.communicate(timeout=60)
    assert proc.returncode == 3 and "did not complete the restore" in err, err
    assert case.latest() == before and len(list(case.out.glob("opensolid-backup-*.tar.gz"))) == 2


@needs_pg
@pytest.mark.parametrize("stage", ["dump", "trial"])
@pytest.mark.parametrize("number", [signal.SIGTERM, signal.SIGINT, getattr(signal, "SIGKILL", 9)])
def test_interrupted_backup_keeps_latest(case: Case, tmp_path: Path, stage: str, number: signal.Signals) -> None:
    assert case.backup().returncode == 0
    before, source = case.latest(), _state(case.url)
    if stage == "trial":
        proc, active = _slow_trial(case, tmp_path)
    else:
        tools, marker = tmp_path / "bin", tmp_path / "started"
        tools.mkdir()
        (tools / "pg_dump").write_text(f'#!/bin/sh\n"{shutil.which("pg_dump")}" "$@"\ntouch "{marker}"\nexec sleep 60\n')
        (tools / "pg_dump").chmod(0o755)
        proc, active = _start(case, PATH=f"{tools}:{os.environ['PATH']}"), ""
        _wait(marker.exists)
    proc.send_signal(number)
    if active:
        case.server.run(f"SELECT pg_terminate_backend(pid) {active}")
    assert proc.wait(timeout=60) != 0
    assert case.latest() == before and _state(case.url) == source
    assert not list(case.out.glob("*.partial")) and not list(case.out.glob(".latest*"))
    assert case.backup().returncode == 0 and case.latest() != before


@needs_pg
def test_unfinished_check_keeps_the_copy(case: Case, tmp_path: Path) -> None:
    """The reader itself fails: the archive is saved for diagnosis, latest.tar.gz is not changed."""
    assert case.backup().returncode == 0
    code = (
        "import sys, sqlite3; sys.path.insert(0, sys.argv[1]); import backup_tool\n"
        "def fail(*a): raise sqlite3.OperationalError('database or disk is full')\n"
        "backup_tool.read_structure = fail; sys.exit(backup_tool.main(['backup']))"
    )
    before = case.latest()
    res = subprocess.run([sys.executable, "-c", code, str(ROOT / "ops")], env={**os.environ, **case.env},
                         capture_output=True, text=True, check=False)
    assert res.returncode == 3 and "the check was not completed: database or disk is full" in res.stderr, res.stderr
    assert case.latest() == before and len(list(case.out.glob("opensolid-backup-*.tar.gz"))) == 2


@needs_pg
def test_missing_tool_and_bad_trial_address(case: Case) -> None:
    res = case.backup(BACKUP_TRIAL_DATABASE_URL="mysql://u:synthetic@h/db")
    assert res.returncode == 3 and "must be a postgresql:// URL" in res.stderr and "synthetic" not in res.stderr
    assert case.latest() is None
