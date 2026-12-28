"""Does the database structure match its migration version (OPS-12). Standard library only, never writes.

Expected structure: the DDL in SCHEMA_STEPS, executed in an empty in-memory SQLite database.
Actual structure: SQLite catalog, or the SQL text that pg_restore makes of a PostgreSQL archive.
Both are reduced to the same form, {table: {item: definition}}, and compared item by item.

Not compared, because released builds differ in it or it cannot break the application: column order,
constraint names, server defaults, NOT NULL of the time stamps in TIMESTAMPS.
Messages contain names of tables, columns and constraints, never stored values, defaults or expressions.
"""

from __future__ import annotations

import re
import sqlite3
from collections.abc import Iterable
from contextlib import closing

from pg_script import ID, QNAME, Statement, shown, shown_table

Schema = dict[str, dict[str, str]]

# What each migration adds. Keep in step with backend/alembic/versions: a frozen copy, not an import,
# because models describe only the newest version. backend/tests/test_schema_check.py compares them.
SCHEMA_STEPS: tuple[tuple[str, str], ...] = (
    (
        "0001_initial_schema",
        """
CREATE TABLE organizations (
    org_id VARCHAR(64) NOT NULL PRIMARY KEY, name VARCHAR(255) NOT NULL, created_at DATETIME);
CREATE TABLE users (
    user_id VARCHAR(64) NOT NULL PRIMARY KEY, email VARCHAR(255) NOT NULL UNIQUE,
    display_name VARCHAR(255) NOT NULL, is_active BOOLEAN NOT NULL, created_at DATETIME);
CREATE TABLE memberships (
    id INTEGER NOT NULL PRIMARY KEY,
    org_id VARCHAR(64) NOT NULL REFERENCES organizations (org_id) ON DELETE CASCADE,
    user_id VARCHAR(64) NOT NULL REFERENCES users (user_id) ON DELETE CASCADE,
    role VARCHAR(32) NOT NULL, can_export BOOLEAN NOT NULL, can_remote_assist BOOLEAN NOT NULL,
    created_at DATETIME, UNIQUE (org_id, user_id));
CREATE INDEX ix_memberships_org_id ON memberships (org_id);
CREATE INDEX ix_memberships_user_id ON memberships (user_id);
CREATE TABLE projects (
    project_id VARCHAR(64) NOT NULL PRIMARY KEY,
    org_id VARCHAR(64) NOT NULL REFERENCES organizations (org_id) ON DELETE CASCADE,
    name VARCHAR(255) NOT NULL, default_unit VARCHAR(16) NOT NULL, schema_version VARCHAR(16) NOT NULL,
    owner_id VARCHAR(64) NOT NULL, description TEXT NOT NULL, created_at DATETIME, updated_at DATETIME);
CREATE INDEX ix_projects_org_id ON projects (org_id);
CREATE TABLE artifacts (
    artifact_id VARCHAR(64) NOT NULL PRIMARY KEY,
    org_id VARCHAR(64) NOT NULL REFERENCES organizations (org_id) ON DELETE CASCADE,
    project_id VARCHAR(64) NOT NULL REFERENCES projects (project_id) ON DELETE CASCADE,
    kind VARCHAR(32) NOT NULL, title VARCHAR(255) NOT NULL, article VARCHAR(128) NOT NULL,
    material_code VARCHAR(64) NOT NULL, current_rev INTEGER NOT NULL, status VARCHAR(32) NOT NULL,
    is_stale BOOLEAN NOT NULL, stale_reason TEXT, unpublished_reason TEXT, derived_from VARCHAR(128),
    owner_app VARCHAR(32) NOT NULL, confirmed_contour_hash VARCHAR(128),
    confirmed_contour_face_ref VARCHAR(255), created_at DATETIME, updated_at DATETIME);
CREATE INDEX ix_artifacts_org_id ON artifacts (org_id);
CREATE INDEX ix_artifacts_project_id ON artifacts (project_id);
CREATE INDEX ix_artifacts_org_project ON artifacts (org_id, project_id);
CREATE TABLE revisions (
    id INTEGER NOT NULL PRIMARY KEY, org_id VARCHAR(64) NOT NULL,
    artifact_id VARCHAR(64) NOT NULL REFERENCES artifacts (artifact_id) ON DELETE CASCADE,
    rev INTEGER NOT NULL, status VARCHAR(32) NOT NULL, snapshot JSON NOT NULL, metrics JSON NOT NULL,
    geometry_hash VARCHAR(64), author_id VARCHAR(64) NOT NULL, reviewer_id VARCHAR(64), decision_reason TEXT,
    decision_signature VARCHAR(128), release_blocked BOOLEAN NOT NULL, created_at DATETIME,
    UNIQUE (artifact_id, rev));
CREATE INDEX ix_revisions_org_id ON revisions (org_id);
CREATE INDEX ix_revisions_artifact_id ON revisions (artifact_id);
CREATE TABLE comments (
    comment_id VARCHAR(64) NOT NULL PRIMARY KEY, org_id VARCHAR(64) NOT NULL,
    artifact_id VARCHAR(64) NOT NULL REFERENCES artifacts (artifact_id) ON DELETE CASCADE,
    rev INTEGER NOT NULL, author_id VARCHAR(64) NOT NULL, body TEXT NOT NULL, created_at DATETIME);
CREATE INDEX ix_comments_org_id ON comments (org_id);
CREATE INDEX ix_comments_artifact_id ON comments (artifact_id);
CREATE TABLE transfers (
    transfer_id VARCHAR(64) NOT NULL PRIMARY KEY, org_id VARCHAR(64) NOT NULL, project_id VARCHAR(64) NOT NULL,
    schema_version VARCHAR(16) NOT NULL, event_id VARCHAR(128) NOT NULL, operation_id VARCHAR(128) NOT NULL,
    source_app VARCHAR(32) NOT NULL, source_artifact_id VARCHAR(128) NOT NULL, source_rev INTEGER NOT NULL,
    target_app VARCHAR(32) NOT NULL, kind VARCHAR(64) NOT NULL, route_id VARCHAR(16) NOT NULL,
    occurred_at DATETIME NOT NULL, payload JSON NOT NULL, status VARCHAR(32) NOT NULL, result_ref JSON,
    decision_reason TEXT, author_id VARCHAR(64) NOT NULL, is_stale BOOLEAN NOT NULL, test_stub BOOLEAN NOT NULL,
    created_at DATETIME);
CREATE INDEX ix_transfers_org_id ON transfers (org_id);
CREATE INDEX ix_transfers_project_id ON transfers (project_id);
CREATE INDEX ix_transfers_org_event ON transfers (org_id, event_id);
CREATE TABLE operations (
    operation_id VARCHAR(64) NOT NULL PRIMARY KEY, org_id VARCHAR(64) NOT NULL, kind VARCHAR(64) NOT NULL,
    status VARCHAR(32) NOT NULL, progress_pct INTEGER NOT NULL, result JSON, error JSON,
    cancel_requested BOOLEAN NOT NULL, created_at DATETIME, updated_at DATETIME);
CREATE INDEX ix_operations_org_id ON operations (org_id);
CREATE TABLE idempotency_records (
    id INTEGER NOT NULL PRIMARY KEY, org_id VARCHAR(64) NOT NULL, scope VARCHAR(128) NOT NULL,
    idempotency_key VARCHAR(128) NOT NULL, fingerprint VARCHAR(64), status_code INTEGER NOT NULL,
    response_body JSON NOT NULL, created_at DATETIME, UNIQUE (org_id, scope, idempotency_key));
CREATE INDEX ix_idempotency_records_org_id ON idempotency_records (org_id);
CREATE TABLE outbox_events (
    event_id VARCHAR(64) NOT NULL PRIMARY KEY, org_id VARCHAR(64) NOT NULL, topic VARCHAR(64) NOT NULL,
    operation_key VARCHAR(128) NOT NULL, payload JSON NOT NULL, status VARCHAR(32) NOT NULL,
    attempts INTEGER NOT NULL, created_at DATETIME);
CREATE INDEX ix_outbox_events_org_id ON outbox_events (org_id);
CREATE TABLE jobs (
    job_id VARCHAR(64) NOT NULL PRIMARY KEY, org_id VARCHAR(64) NOT NULL,
    operation_id VARCHAR(64) NOT NULL REFERENCES operations (operation_id) ON DELETE CASCADE,
    kind VARCHAR(64) NOT NULL, payload JSON NOT NULL, status VARCHAR(32) NOT NULL, attempts INTEGER NOT NULL,
    cancel_requested BOOLEAN NOT NULL, created_at DATETIME, updated_at DATETIME);
CREATE INDEX ix_jobs_org_id ON jobs (org_id);
CREATE INDEX ix_jobs_operation_id ON jobs (operation_id);
CREATE TABLE audit_logs (
    id INTEGER NOT NULL PRIMARY KEY, occurred_at DATETIME, org_id VARCHAR(64) NOT NULL,
    actor_id VARCHAR(64) NOT NULL, actor_role VARCHAR(32) NOT NULL, action VARCHAR(64) NOT NULL,
    target_type VARCHAR(64) NOT NULL, target_id VARCHAR(128) NOT NULL, prev_rev INTEGER, new_rev INTEGER,
    trace_id VARCHAR(64) NOT NULL, outcome VARCHAR(32) NOT NULL, meta JSON NOT NULL);
CREATE INDEX ix_audit_logs_occurred_at ON audit_logs (occurred_at);
CREATE INDEX ix_audit_logs_org_id ON audit_logs (org_id);
CREATE INDEX ix_audit_logs_action ON audit_logs (action);
CREATE TABLE external_id_mappings (
    id INTEGER NOT NULL PRIMARY KEY, org_id VARCHAR(64) NOT NULL, external_app VARCHAR(32) NOT NULL,
    external_id VARCHAR(128) NOT NULL, internal_artifact_id VARCHAR(64) NOT NULL, created_at DATETIME,
    UNIQUE (org_id, external_app, external_id));
CREATE INDEX ix_external_id_mappings_org_id ON external_id_mappings (org_id);
CREATE TABLE diagnostic_quarantine (
    id INTEGER NOT NULL PRIMARY KEY, org_id VARCHAR(64) NOT NULL, trace_id VARCHAR(64) NOT NULL,
    reason VARCHAR(255) NOT NULL, raw_envelope JSON NOT NULL, created_at DATETIME);
CREATE INDEX ix_diagnostic_quarantine_org_id ON diagnostic_quarantine (org_id);
CREATE TABLE conflicts (
    conflict_id VARCHAR(64) NOT NULL PRIMARY KEY, org_id VARCHAR(64) NOT NULL, artifact_id VARCHAR(64) NOT NULL,
    base_rev INTEGER NOT NULL, server_rev INTEGER NOT NULL, base_snapshot JSON NOT NULL,
    local_snapshot JSON NOT NULL, server_snapshot JSON NOT NULL, status VARCHAR(32) NOT NULL,
    resolution_artifact_id VARCHAR(64), resolution_note TEXT, created_at DATETIME);
CREATE INDEX ix_conflicts_org_id ON conflicts (org_id);
CREATE INDEX ix_conflicts_artifact_id ON conflicts (artifact_id);
""",
    ),
    ("0002_v1_1_contour_data", "ALTER TABLE artifacts ADD COLUMN confirmed_contour_data JSON;"),
    (
        "0003_v1_2_schema_upgrade",
        """
ALTER TABLE artifacts ADD COLUMN snapshot_version INTEGER NOT NULL DEFAULT 1;
ALTER TABLE jobs ADD COLUMN max_attempts INTEGER NOT NULL DEFAULT 3;
ALTER TABLE jobs ADD COLUMN worker_id VARCHAR(128);
ALTER TABLE jobs ADD COLUMN lease_until DATETIME;
""",
    ),
    (
        "0004_conflict_context",
        """
CREATE TABLE conflict_contexts (
    conflict_id VARCHAR(64) NOT NULL PRIMARY KEY REFERENCES conflicts (conflict_id) ON DELETE CASCADE,
    org_id VARCHAR(64) NOT NULL, project_id VARCHAR(64) NOT NULL, author_id VARCHAR(64) NOT NULL,
    base_snapshot_version INTEGER, server_snapshot_version INTEGER NOT NULL);
CREATE INDEX ix_conflict_contexts_org_id ON conflict_contexts (org_id);
CREATE INDEX ix_conflict_contexts_author_id ON conflict_contexts (author_id);
""",
    ),
)
# Alembic creates them nullable, the application (create_all) NOT NULL; it always fills them itself
TIMESTAMPS = frozenset({"created_at", "updated_at", "occurred_at"})
PG_TYPES = {"timestamp with time zone": "DATETIME", "character varying": "VARCHAR"}


def _column(name: str, kind: str, required: bool, generated: bool = False) -> str:
    null = "" if name in TIMESTAMPS else " NOT NULL" if required else " NULL"
    return f"{kind.upper()}{null}{', generated' if generated else ''}"


def _unique(columns: Iterable[str]) -> str:
    return f"UNIQUE ({', '.join(sorted(columns))})"


# ---------------- SQLite ----------------
_QUOTED = re.compile(r"""'(?:[^']|'')*'|"(?:[^"]|"")*"|`[^`]*`|\[[^\]]*\]|--[^\n]*|/\*.*?\*/""", re.S)
# The catalog functions do not show these clauses. ON CONFLICT here can silently drop rows
_CLAUSES = re.compile(r"\b(CHECK|COLLATE|ON\s+CONFLICT|DEFERRABLE)\b", re.I)


def read_sqlite(conn: sqlite3.Connection) -> Schema:
    schema: Schema = {}
    for table, sql in conn.execute("SELECT name, sql FROM sqlite_master WHERE type = 'table'").fetchall():
        name = '"' + table.replace('"', '""') + '"'
        items = schema[table] = {}
        columns = conn.execute(f"PRAGMA table_xinfo({name})").fetchall()
        indexes = conn.execute(f"PRAGMA index_list({name})").fetchall()
        key = [c[1] for c in sorted(columns, key=lambda c: c[5]) if c[5]]
        # Only this form of the key gets its number from SQLite; the application relies on it
        rowid = len(key) == 1 and not any(i[3] == "pk" for i in indexes)
        for _cid, column, kind, required, _default, pk, hidden in columns:
            items[column] = _column(column, kind, required, bool(pk) and rowid and kind.upper() == "INTEGER")
            if hidden:
                items[column] += ", computed"
        if key:
            items[f"PRIMARY KEY ({', '.join(key)})"] = ""
        for _seq, index, unique, origin, partial in indexes:
            if origin == "pk":
                continue
            quoted = '"' + index.replace('"', '""') + '"'
            parts = [r for r in conn.execute(f"PRAGMA index_xinfo({quoted})") if r[5]]
            plain = not partial and all(p[2] and not p[3] and p[4] == "BINARY" for p in parts)
            if unique:
                items[_unique(p[2] for p in parts) if plain else f"UNIQUE INDEX {index}"] = ""
            else:
                items[index] = f"INDEX ({', '.join(p[2] for p in parts)})" if plain else "INDEX of another kind"
        links: dict[int, list[tuple[str, ...]]] = {}
        for number, _seq, *link in conn.execute(f"PRAGMA foreign_key_list({name})"):
            links.setdefault(number, []).append(tuple(map(str, link)))
        for link in links.values():
            target, _from, _to, on_update, on_delete, _match = link[0]
            rule = "".join(f" ON {e} {a}" for e, a in (("UPDATE", on_update), ("DELETE", on_delete)) if a != "NO ACTION")
            items[_foreign_key([x[1] for x in link], target, [x[2] for x in link])] = rule.strip()
        for clause in _CLAUSES.findall(_QUOTED.sub(" ", sql or "")):
            items[f"{' '.join(clause.upper().split())} clause"] = ""
    return schema


def _foreign_key(columns: Iterable[str], target: str, target_columns: Iterable[str]) -> str:
    return f"FOREIGN KEY ({', '.join(columns)}) REFERENCES {target} ({', '.join(target_columns)})"


# ---------------- PostgreSQL ----------------
STORAGE = r"(?: WITH \([^()]*\))?"  # fillfactor and the like: tuning, not structure
_COLUMNS = rf"\(({ID}(?:, {ID})*)\)"
_BEHAVIOUR = (  # kind, statement with the name and the table
    ("TRIGGER", re.compile(rf"CREATE (?:CONSTRAINT )?TRIGGER (?P<name>{ID}) [^()]*? ON (?P<table>{QNAME}) .*")),
    ("RULE", re.compile(rf"CREATE RULE (?P<name>{ID}) AS ON [A-Z]+ TO (?P<table>{QNAME}) .*")),
    ("POLICY", re.compile(rf"CREATE POLICY (?P<name>{ID}) ON (?P<table>{QNAME})(?: .*)?")),
    ("ROW SECURITY", re.compile(rf"ALTER TABLE (?:ONLY )?(?P<table>{QNAME}) (?P<name>ENABLE|FORCE) ROW LEVEL SECURITY")),
)


class PgSchema:
    """Collects the structure of the schema public from the statements of pg_restore, without the table data.

    Whatever does not have the layout of the released schema is recorded as a difference, not skipped.
    """

    def __init__(self) -> None:
        self.schema: Schema = {}
        self.behaviour: list[str] = []

    def feed(self, s: Statement) -> None:
        text = s.text
        if m := re.match(rf"CREATE (UNLOGGED )?TABLE ({QNAME}) ", text):
            if name := self._public(s, m[2]):
                body = s.body()
                items = self.schema[name] = self._columns(s, body[0] if body else [])
                if m[1] or not body or " OF " in text.split("(")[0] or not re.fullmatch(STORAGE, body[1]):
                    items["special table options"] = ""
        elif m := re.match(
            rf"ALTER TABLE (?:ONLY )?({QNAME}) ALTER COLUMN ({ID})"
            r" (?:SET DEFAULT nextval\(|ADD GENERATED (?:ALWAYS|BY DEFAULT) AS IDENTITY)", text,
        ):
            items = self.schema.get(self._public(s, m[1]), {})
            if column := s.name(m[2]) if s.name(m[2]) in items else "":
                items[column] = items[column].removesuffix(", generated") + ", generated"
        elif m := re.match(rf"CREATE (UNIQUE )?INDEX ({ID}) ON (?:ONLY )?({QNAME}) (.*)", text):
            self._index(s, m)
        elif m := re.match(rf"ALTER TABLE (?:ONLY )?({QNAME}) ADD CONSTRAINT ({ID}) (.*)", text):
            self._constraint(s, m)
        else:
            for kind, pattern in _BEHAVIOUR:
                if (m := pattern.fullmatch(text)) and self._public(s, m["table"]):
                    name = "" if kind == "ROW SECURITY" else f" {shown(s.name(m['name']))}"
                    self.behaviour.append(f"{kind} {shown_table(s.table(m['table']))}{name}")

    @staticmethod
    def _public(s: Statement, raw: str) -> str:
        schema, name = s.table(raw)
        return name if schema == "public" else ""

    @staticmethod
    def _columns(s: Statement, body: list[str]) -> dict[str, str]:
        items: dict[str, str] = {}
        for item in body:
            if m := re.match(rf"CONSTRAINT ({ID}) ", item):
                items[f"CONSTRAINT {s.name(m[1])}"] = ""
            elif m := re.fullmatch(rf"({ID}) (.+?)(?: CONSTRAINT {ID})?( NOT NULL)?", item):
                kind, *default = re.split(r" DEFAULT | GENERATED ", m[2], maxsplit=1)
                for pg, common in PG_TYPES.items():
                    kind = kind.replace(pg, common)
                column = s.name(m[1])
                items[column] = _column(column, kind, bool(m[3]), bool(default) and default[0].startswith("nextval("))
                if " GENERATED " in m[2]:
                    items[column] += ", computed"
            else:
                items["unreadable column definition"] = ""
        return items

    def _index(self, s: Statement, m: re.Match[str]) -> None:
        if (table := self._public(s, m[3])) not in self.schema:
            return
        items, index = self.schema[table], s.name(m[2])
        plain = re.fullmatch(rf"USING btree {_COLUMNS}{STORAGE}", m[4])
        if m[1]:
            items[_unique(s.names(plain[1])) if plain else f"UNIQUE INDEX {index}"] = ""
        else:
            items[index] = f"INDEX ({', '.join(s.names(plain[1]))})" if plain else "INDEX of another kind"

    def _constraint(self, s: Statement, m: re.Match[str]) -> None:
        table = self._public(s, m[1])
        if not table:
            return
        items = self.schema.setdefault(table, {})
        if k := re.fullmatch(rf"(PRIMARY KEY|UNIQUE) {_COLUMNS}{STORAGE}", m[3]):
            names = s.names(k[2])
            items[_unique(names) if k[1] == "UNIQUE" else f"PRIMARY KEY ({', '.join(names)})"] = ""
        elif (k := re.fullmatch(
            rf"FOREIGN KEY {_COLUMNS} REFERENCES ({QNAME}) ?{_COLUMNS}((?: ON (?:UPDATE|DELETE) [A-Z ]+?)*)", m[3]
        )) and self._public(s, k[2]):
            items[_foreign_key(s.names(k[1]), s.table(k[2])[1], s.names(k[3]))] = k[4].strip()
        else:  # CHECK, EXCLUDE, NOT VALID, DEFERRABLE, NULLS NOT DISTINCT...
            items[f"CONSTRAINT {s.name(m[2])}"] = ""


# ---------------- Comparison ----------------
def expected_schemas() -> dict[str, Schema]:
    result = {}
    with closing(sqlite3.connect(":memory:")) as conn:
        for revision, ddl in SCHEMA_STEPS:
            conn.executescript(ddl)
            result[revision] = read_sqlite(conn)
    return result


def generated_columns() -> list[tuple[str, str]]:
    """(table, column) of every automatic number in the newest release."""
    latest = expected_schemas()[SCHEMA_STEPS[-1][0]]
    return [(t, c) for t, items in latest.items() for c, d in items.items() if d.endswith(", generated")]


def _is_extra_index(definition: str) -> bool:
    return definition.startswith("INDEX")  # not unique: speeds up queries, rejects nothing


def _differences(actual: Schema, expected: Schema, latest: Schema) -> tuple[list[str], list[str], list[str]]:
    """(already has, lacks, other definition)"""
    # The application creates missing tables (never columns) at start, so a complete new table is fine in any version
    early = {t: items for t, items in latest.items() if t not in expected and t in actual}
    extra, lacks, other = [], [], []
    for table, items in (expected | early).items():
        if table not in actual:
            lacks.append(table)
            continue
        found = actual[table]
        lacks += [f"{table}.{i}" for i in items.keys() - found.keys()]
        extra += [f"{table}.{i}" for i in found.keys() - items.keys() if not _is_extra_index(found[i])]
        other += [
            f"{table}.{i} (expected {items[i] or 'no actions'})" for i in items.keys() & found.keys() if items[i] != found[i]
        ]
    if early and any(p.split(".")[0] in early for p in (*extra, *lacks, *other)):
        extra += [f"incomplete table {t}" for t in early]
    return sorted(extra), sorted(lacks), sorted(other)


def _describe(differences: tuple[list[str], ...]) -> str:
    return " and ".join(
        f"{title} {', '.join(items[:10])}" + (f" (+{len(items) - 10} more)" if len(items) > 10 else "")
        for title, items in zip(("already has", "lacks", "has another definition of"), differences, strict=True)
        if items
    )


def schema_problem(actual: Schema, versions: list[str]) -> str | None:
    """Why the structure does not belong to the recorded version, or None. `versions`: rows of alembic_version."""
    if leftover := sorted(t for t in actual if t.startswith("_alembic_tmp_")):
        return f"unfinished table copy {', '.join(leftover)}"
    known = expected_schemas()
    latest = known[SCHEMA_STEPS[-1][0]]
    if not versions:  # created by the application without Alembic: any released schema, but not a mix
        found = {revision: _differences(actual, schema, latest) for revision, schema in known.items()}
        nearest = min(found, key=lambda r: sum(map(len, found[r])))
        if not any(found[nearest]):
            return None
        return f"the database has no version and its columns match no release, compared with {nearest} it {_describe(found[nearest])}"
    # The stored value is not shown: it is unknown, so it may be any text
    if unknown := sum(v not in known for v in versions):
        rows = f" ({unknown} of {len(versions)} rows of alembic_version)" if len(versions) > 1 else ""
        return f"the recorded version is unknown to this release{rows}. It knows {', '.join(known)}"
    if len(versions) > 1:
        return f"alembic_version has {len(versions)} rows instead of one: {', '.join(sorted(versions))}"
    differences = _differences(actual, known[versions[0]], latest)
    if not any(differences):
        return None
    return f"version is {versions[0]}, but the database {_describe(differences)}"


def additions(actual: Schema) -> list[str]:
    """Harmless objects that no migration creates: other tables and non-unique indexes."""
    latest = expected_schemas()[SCHEMA_STEPS[-1][0]]
    tables = [t for t in actual if t not in latest and t != "alembic_version" and not t.startswith("sqlite_")]
    indexes = [
        f"{t}.{i}" for t, items in latest.items() for i, d in actual.get(t, {}).items() if i not in items and _is_extra_index(d)
    ]
    return sorted(tables + indexes)
