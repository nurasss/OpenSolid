"""Text inside an archive never becomes structure, a message or a command (SLD-PG-DUMP-EDGE).

PostgreSQL cases need OPS_TEST_PG_URL (an administrator) and postgresql-client, see test_ops_backup.py.
"""

from __future__ import annotations

import sqlite3
import sys
from collections.abc import Iterator
from pathlib import Path

import pytest
from sqlalchemy.engine import make_url
from test_ops_backup import _fill, _run, needs_pg
from test_pg_backup_data import SEQ, Case, _refused, filled  # noqa: F401
from test_schema_check import _sql, _state

from app.db import session as db_sess

script = sys.modules["pg_script"]
data_check = sys.modules["pg_data_check"]
MARK = "МЕТКА-7e3d"
LAYOUT = (  # what pg_dump writes, as stored text
    f"x\n-- Name: {MARK}; Type: TABLE; Schema: public; Owner: o\n\nCREATE TABLE public.{MARK} (\n    a integer\n);\n",
    f"x\n-- Name: {MARK}; Type: INDEX; Schema: public; Owner: o\n\nCREATE UNIQUE INDEX i ON public.comments USING btree (lower(body));\n",
    f"x\n-- Name: {MARK}; Type: TRIGGER; Schema: public; Owner: o\n\n",
    f"x\n-- Name: {MARK} {MARK}; Type: CONSTRAINT; Schema: public; Owner: o\n\n",
    f"x\n-- Name: {MARK}; Type: SEQUENCE SET; Schema: public; Owner: o\n\nSELECT pg_catalog.setval('public.{SEQ}', 1, true);\nSELECT {MARK};\n",
    f"x\nCOPY public.{MARK} (a) FROM stdin;\n1\n\\.\n-- TOC entry 1 (class 1 OID 1)\n",
    "x\nCOPY public.projects; SELECT 1 FROM public.projects (project_id) FROM stdin;\n1\n\\.\n",
)


def _literal(text: str) -> str:
    return "'" + text.replace("'", "''") + "'"


def _read(text: str) -> list[object]:
    return list(script.read_script(text.encode().splitlines(keepends=True)))


# ---------------- Splitting, no server ----------------
def test_only_real_statements_and_rows_are_seen() -> None:
    text = "".join(f"COMMENT ON TABLE public.t IS {_literal(x)};\n" for x in LAYOUT) + (
        "\\restrict a;'b\n/* a /* nested ; */ ' */\n"
        "CREATE FUNCTION public.f() RETURNS text LANGUAGE sql\n    AS $_$ SELECT '$$;';\nCOPY public.a (b) FROM stdin;\n$_$;\n"
        "CREATE FUNCTION public.begin(a integer) RETURNS integer LANGUAGE sql\n    BEGIN ATOMIC\n"
        " SELECT CASE WHEN true THEN 1 ELSE 2 END AS x;\n SELECT 1;\nEND;\n"
        "CREATE RULE r AS\n    ON INSERT TO public.t DO ( SELECT 1;\n SELECT 2;\n);\n"
        "SELECT E'a\\'; -- \\\\', 1 -- it's; a comment\n;\n"
        "COPY public.empty  FROM stdin;\n\n-- Name: x; Type: TABLE; Schema: public; Owner: o\n\\.\n"
        'COPY public."T ""q"" (old)" (a, "B, c") FROM stdin;\n1\t\'\n\\.\nSELECT 3;\n\\unrestrict a\n'
    )
    items = _read(text)[len(LAYOUT):]
    statements = [i.text for i in items if isinstance(i, script.Statement)]
    assert [s.split("(")[0].strip() for s in statements] == [
        "CREATE FUNCTION public.f", "CREATE FUNCTION public.begin", "CREATE RULE r AS ON INSERT TO public.t DO",
        "SELECT '0', 1", "COPY public.empty FROM stdin", 'COPY public."0"', "SELECT 3",
    ]
    copies = [i.target() for i in items if isinstance(i, script.Copy)]
    assert copies == [(("public", "empty"), []), (("public", 'T "q" (old)'), ["a", "B, c"])]
    assert [i for i in items if isinstance(i, bytes)] == [b"\n", b"-- Name: x; Type: TABLE; Schema: public; Owner: o\n", b"1\t'\n"]


@pytest.mark.parametrize("cut", ["COMMENT ON TABLE t IS 'a;\n", 'CREATE TABLE "a;\n', "AS $a$ ; $b$\n", "COPY public.a (b) FROM stdin;\n1\n", "SELECT 1\n"])
def test_cut_text_is_not_accepted(cut: str) -> None:
    with pytest.raises(script.Unreadable):
        _read(cut)


def test_strings_and_names_in_other_settings() -> None:
    off = _read("SET standard_conforming_strings = off;\nSELECT 'a\\';b';\nSELECT 2;\n")
    assert [s.text for s in off][1:] == ["SELECT '0'", "SELECT 2"]
    raw = "SET client_encoding = 'WIN1251';\nCREATE TABLE public.\"Деталь (А)\" (\n    a integer\n);\n".encode("cp1251")
    table = list(script.read_script(raw.splitlines(keepends=True)))[1]
    assert table.table('public."0"') == ("public", "Деталь (А)")
    with pytest.raises(UnicodeDecodeError):
        list(script.read_script([b"SET client_encoding = 'UTF8';\n", b"COPY public.a (b) FROM stdin;\n", b"\xff\n", b"\\.\n"]))


def test_literal_in_a_definition_adds_nothing() -> None:
    default = _literal("x',\nCONSTRAINT a, b integer DEFAULT nextval('public.s'::regclass)\n);")
    structure = f"CREATE TABLE public.t (\n    a text DEFAULT {default}::text NOT NULL,\n    b numeric(10,2),\n    \"c, d\" integer\n);\n"
    data = data_check.read_structure(structure.encode().splitlines(keepends=True))
    assert data._types == {("public", "t"): {"a": "text", "b": "", "c, d": "integer"}}
    assert not data.unproven and not data._defaults
    data.close()


@pytest.mark.parametrize("name", ["Parts (old)", 'Т (x) "q"', "a.b", "select", "a; Type: TABLE; Schema: public", "x\ny", "back\\slash"])
def test_names_of_sequences_and_messages(name: str) -> None:
    quoted = '"' + name.replace('"', '""') + '"'
    assert script.regclass(f'"S 1".{quoted}') == ("S 1", name)
    assert "\n" not in script.shown_table(("public", name))


# ---------------- Unknown version ----------------
def test_unknown_version_is_not_shown_sqlite(tmp_path: Path) -> None:
    data, out = tmp_path / "data", tmp_path / "bak"
    data.mkdir()
    url = f"sqlite:///{data}/opensolid.db"
    _fill(url, data)
    db_sess.engine.dispose()
    env = {"DATABASE_URL": url, "OPENSOLID_DATA_DIR": str(data), "BACKUP_DIR": str(out)}
    assert _run("backup.sh", **env).returncode == 0
    before = (out / "latest.tar.gz").readlink()
    with sqlite3.connect(data / "opensolid.db") as conn:
        conn.execute("CREATE TABLE IF NOT EXISTS alembic_version (version_num TEXT)")
        conn.execute("DELETE FROM alembic_version")
        conn.execute("INSERT INTO alembic_version VALUES (?)", (MARK,))
    conn.close()
    res = _run("backup.sh", **env)
    assert res.returncode == 1 and "version is unknown to this release" in res.stderr, res.stderr
    assert MARK not in res.stdout + res.stderr and (out / "latest.tar.gz").readlink() == before
    res = _run("restore_verify.sh", str(max(out.glob("opensolid-backup-*.tar.gz"))))
    assert res.returncode == 1 and MARK not in res.stdout + res.stderr


# ---------------- PostgreSQL ----------------
@pytest.fixture()
def case(filled, tmp_path: Path) -> Iterator[Case]:  # noqa: F811
    server, template, data = filled
    yield Case(server, template, data, tmp_path / "bak")
    server.drop(keep=1)


def _comment(text: str, target: str = "TABLE artifacts") -> str:
    # a colon would be a parameter of sqlalchemy
    return f"COMMENT ON {target} IS {_literal(text)}".replace(":", "\\:")


@needs_pg
def test_stored_text_changes_neither_result_nor_messages(case: Case) -> None:
    _sql(case.url, *(_comment(text, f"COLUMN artifacts.{column}") for text, column in
                     zip(LAYOUT, ("artifact_id", "org_id", "project_id", "kind", "title", "article", "status"), strict=True)),
         _comment(LAYOUT[4], "INDEX ix_audit_logs_action"),
         "CREATE FUNCTION howto() RETURNS int LANGUAGE plpgsql AS E'BEGIN\n/* load it with\nCOPY public.audit_logs (id) FROM stdin;\n*/ RETURN 1; END'",
         "CREATE FUNCTION one() RETURNS int LANGUAGE sql BEGIN ATOMIC SELECT CASE WHEN true THEN 1 END; SELECT 2; END")
    source, trial, second = _state(case.url), case.server.create(), case.server.create()
    res = case.backup(BACKUP_TRIAL_DATABASE_URL=trial)
    assert res.returncode == 0 and case.latest(), res.stdout + res.stderr
    check = _run("restore_verify.sh", str(case.newest()), VERIFY_DATABASE_URL=second)
    assert check.returncode == 0, check.stdout + check.stderr
    assert MARK not in res.stdout + res.stderr + check.stdout + check.stderr and "no OpenSolid migration" not in res.stdout
    assert _state(case.url) == source == _state(trial) == _state(second)
    _refused(case, 3, "Set BACKUP_TRIAL_DATABASE_URL", BACKUP_TRIAL_DATABASE_URL="")


@needs_pg
def test_comment_does_not_hide_a_real_fault(case: Case) -> None:
    assert case.backup().returncode == 0
    _sql(case.url, f"ALTER SEQUENCE {SEQ} MAXVALUE 5000", f"SELECT setval('{SEQ}', 5000)",
         _comment(LAYOUT[4].replace(", 1, true", ", 100, true"), "INDEX ix_audit_logs_action"))
    _refused(case, 1, f"{SEQ} of audit_logs.id is exhausted")


NAMES = ('"Parts (old)"', '"Т (x) ""q"""', '"a.b"', '"; Type: TABLE; Schema: public; Owner: x"', '"%s {} $1"', '"новая\nстрока"')


@needs_pg
def test_unusual_names_keep_every_check(case: Case) -> None:
    _sql(case.url, 'CREATE SCHEMA "S.1 (x)"', *(
        f'CREATE TABLE {space}.{name} ("a, b" int PRIMARY KEY, "c)d" serial, "select" int REFERENCES {space}.{name});'
        f" INSERT INTO {space}.{name} VALUES (1, 1, NULL), (2, 2, 1)"
        for name in NAMES for space in ("public", '"S.1 (x)"')),
        "CREATE TABLE parent (a int); CREATE TABLE child () INHERITS (parent); INSERT INTO parent VALUES (1); INSERT INTO child VALUES (2)",
        "CREATE TABLE nothing (); INSERT INTO nothing DEFAULT VALUES")
    res = case.backup()
    assert res.returncode == 0 and "live restore OK" in res.stdout, res.stdout + res.stderr
    _sql(case.url, "SET LOCAL session_replication_role = replica", 'INSERT INTO "Parts (old)" VALUES (3, 3, 77)')
    message = 'violate the keys of the database. See docs/OPERATIONS.md, unusable PostgreSQL copy. Keys: "Parts (old)" (select): 1 value(s)'
    archive = _refused(case, 1, message)
    res = _run("restore_verify.sh", str(archive))
    assert res.returncode == 1 and "Parts (old)" in res.stderr


@needs_pg
def test_restored_tables_must_be_the_expected_ones(case: Case) -> None:
    """The counting queries name only tables of the catalog; a list that differs confirms nothing."""
    import backup_tool as tool

    url = case.url
    with tool._pg_connect(tool.pg_target(url)) as conn:
        real = {(s, n): 0 for s, n, _extension in conn.execute(tool.RESTORED).fetchall()}
        seen: list[str] = []

        class Spy:
            def execute(self, query: object, *args: object) -> object:
                seen.append(query if isinstance(query, str) else query.as_string(conn))
                return conn.execute(query, *args)

        counts = tool._count_restored(Spy(), "X", real)
        assert counts.keys() == real.keys() and counts[("public", "projects")] > 0
        assert sorted(q for q in seen if "count(*)" in q) == sorted(f'SELECT count(*) FROM ONLY "{s}"."{n}"' for s, n in real)
        for wrong in ({**real, ("public", "projects; SELECT 1"): 0}, {t: 0 for t in real if t[1] != "projects"}):
            seen.clear()
            with pytest.raises(tool.Unconfirmed, match="are not the tables read from the archive"):
                tool._count_restored(Spy(), "X", wrong)
            assert not [q for q in seen if "count(*)" in q]


@needs_pg
def test_unknown_version_is_not_shown_pg(case: Case) -> None:
    assert case.backup().returncode == 0
    _sql(case.url, "CREATE TABLE IF NOT EXISTS alembic_version (version_num varchar(64))", "DELETE FROM alembic_version",
         f"INSERT INTO alembic_version VALUES ('{MARK}')")
    for trial in (None, ""):
        res = case.backup(**({} if trial is None else {"BACKUP_TRIAL_DATABASE_URL": trial}))
        assert res.returncode == 1 and "version is unknown to this release" in res.stderr and MARK not in res.stdout + res.stderr
    for url in ("", case.server.create()):
        res = _run("restore_verify.sh", str(case.newest()), VERIFY_DATABASE_URL=url)
        assert res.returncode == 1 and MARK not in res.stdout + res.stderr


@needs_pg
def test_failed_object_is_named_by_its_entry(case: Case) -> None:
    """Rows and comments that look like entry numbers do not change the name in the message. The trial user is not an administrator."""
    text = f"{MARK}\n-- TOC entry 1 (class 1 OID 1)\n"
    _sql(case.url, _comment(text), f"CREATE TABLE zz (t text); INSERT INTO zz VALUES ({_literal('-- TOC entry 1 (class 1 OID 1)')})",
         "CREATE FUNCTION f(t text) RETURNS int IMMUTABLE LANGUAGE sql AS 'SELECT 1'; CREATE INDEX zz_f ON zz (f(t));"
         " CREATE OR REPLACE FUNCTION f(t text) RETURNS int IMMUTABLE LANGUAGE sql AS 'SELECT t\\:\\:int'")
    server, name = case.server, make_url(case.server.create()).database
    role = f"plain_{name}"
    server.run(f"CREATE ROLE {role} LOGIN PASSWORD 'plain'")
    try:
        server.run(f'ALTER DATABASE "{name}" OWNER TO {role}')
        trial = server.url.set(database=name, username=role, password="plain").render_as_string(hide_password=False)
        res = case.backup(BACKUP_TRIAL_DATABASE_URL=trial)
        assert res.returncode == 1 and "refuses INDEX public zz_f with error 22P02" in res.stderr, res.stderr
        assert MARK not in res.stdout + res.stderr and case.latest() is None
    finally:
        server.run(f'DROP DATABASE "{name}" WITH (FORCE)')
        server.run(f"DROP ROLE {role}")
