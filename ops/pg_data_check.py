"""Can the rows of a PostgreSQL archive be restored, and can the application go on writing after that (OPS-12).

Standard library only, no server: the input is the SQL text that pg_restore makes of the archive.
- Keys: rows that violate a PRIMARY KEY, UNIQUE or FOREIGN KEY of the archive itself. pg_dump copies such rows
  without a word, and pg_restore then fails on the constraint.
- Counters: the sequence behind every automatic number of the released schema must have a free next value.
Whatever cannot be decided from the text goes to `unproven`, it is never silently taken as good.
Messages contain names and numbers of rows, never stored values.
"""

from __future__ import annotations

import re
import sqlite3
from collections.abc import Iterable, Iterator
from dataclasses import dataclass

from pg_script import ID, LITERAL, QNAME, Copy, Statement, Table, Unreadable, read_script, regclass, shown, shown_table
from schema_check import STORAGE, generated_columns

_COLUMNS = rf"\(({ID}(?:, {ID})*)\)"
# Two values of these types are equal exactly when their COPY text is. Not so for numeric, char(n), citext, COLLATE...
_EXACT = re.compile(
    r"(?:smallint|integer|bigint|boolean|uuid|date|text|character varying(?:\(\d+\))?"
    r"|timestamp(?:\(\d\))? with(?:out)? time zone)(?= DEFAULT | CONSTRAINT | NOT NULL|$)"
)
_LIMITS = {"smallint": 2**15 - 1, "integer": 2**31 - 1, "bigint": 2**63 - 1}
_NEXTVAL = rf"nextval\(({LITERAL})::regclass\)"
FEW_LEFT = 1000  # one export or revision takes several numbers of audit_logs
BATCH = 5000

Key = tuple[Table, tuple[str, ...]]  # table, columns


@dataclass
class Sequence:
    kind: str
    start: int
    step: int
    low: int
    high: int
    cycle: bool
    owner: Key | None = None
    last: int = 0
    called: bool = False

    @classmethod
    def parse(cls, text: str, kind: str = "bigint") -> Sequence:
        if m := re.search(r"\bAS (smallint|integer|bigint)\b", text):
            kind = m[1]

        def number(option: str, default: int) -> int:
            m = re.search(rf"(?<!NO ){option} (-?\d+)", text)
            return int(m[1]) if m else default

        step, limit = number("INCREMENT BY", 1), _LIMITS[kind]
        low = number("MINVALUE", 1 if step > 0 else -limit - 1)
        high = number("MAXVALUE", limit if step > 0 else -1)
        start = number("START WITH", low if step > 0 else high)
        # Without its SEQUENCE SET entry a restored sequence begins from START
        return cls(kind, start, step, low, high, bool(re.search(r"(?<!NO )\bCYCLE\b", text)), last=start)

    def following(self, column_kind: str) -> tuple[int, int] | None:
        """(next value, last value before the end or the wrap), None if the next write fails."""
        limit = _LIMITS.get(column_kind, _LIMITS["bigint"])
        value = self.last + self.step if self.called else self.last
        if not self.low <= value <= self.high:
            if not self.cycle:
                return None
            value = self.low if self.step > 0 else self.high
        end = min(self.high, limit) if self.step > 0 else max(self.low, -limit - 1)
        return (value, end) if -limit - 1 <= value <= limit else None


class PgData:
    """structure() of `pg_restore --schema-only`, plan(), then the full text through copy(), row(), other(), then the problems."""

    def __init__(self) -> None:
        self.unproven: set[str] = set()
        self._types: dict[Table, dict[str, str]] = {}
        self._defaults: dict[Key, Table | None] = {}  # column -> sequence
        self._sequences: dict[Table, Sequence] = {}
        self._unique: dict[Key, str] = {}
        self._links: list[tuple[Key, Key, str]] = []
        self._stores: dict[Key, int] = {}
        self._rows: dict[Key, int] = {}
        self._active: list[tuple[Key, list[int], list[tuple[bytes]]]] = []
        self._width = 0
        # An unnamed SQLite database lives in memory and moves to a private temporary file when it grows
        self._db = sqlite3.connect("")

    def close(self) -> None:
        self._db.close()

    # ---------------- Structure ----------------
    def structure(self, s: Statement) -> None:
        text = s.text
        if m := re.match(rf"CREATE (?:UNLOGGED )?TABLE ({QNAME}) ", text):
            self._table(s, s.table(m[1]))
        elif m := re.fullmatch(rf"CREATE (?:UNLOGGED )?SEQUENCE ({QNAME})(.*)", text):
            self._sequences[s.table(m[1])] = Sequence.parse(m[2])
        elif m := re.fullmatch(rf"ALTER SEQUENCE ({QNAME}) OWNED BY ({QNAME})\.({ID})", text):
            if s.table(m[1]) in self._sequences:
                self._sequences[s.table(m[1])].owner = (s.table(m[2]), (s.name(m[3]),))
        elif m := re.fullmatch(
            rf"ALTER TABLE (?:ONLY )?({QNAME}) ALTER COLUMN ({ID}) ADD GENERATED (?:ALWAYS|BY DEFAULT) AS IDENTITY"
            rf" \( ?SEQUENCE NAME ({QNAME})(.*)\)", text,
        ):
            column, sequence = (s.table(m[1]), (s.name(m[2]),)), s.table(m[3])
            kind = self._types.get(column[0], {}).get(column[1][0], "")
            self._sequences[sequence] = Sequence.parse(m[4], kind if kind in _LIMITS else "bigint")
            self._sequences[sequence].owner, self._defaults[column] = column, sequence
        elif m := re.fullmatch(rf"ALTER TABLE (?:ONLY )?({QNAME}) ALTER COLUMN ({ID}) SET DEFAULT {_NEXTVAL}", text):
            self._defaults[s.table(m[1]), (s.name(m[2]),)] = regclass(s.literal(m[3]))
        elif m := re.match(rf"ALTER (?:FOREIGN )?(?:TABLE|DOMAIN) (?:ONLY )?({QNAME}) ADD CONSTRAINT ({ID}) (.*)", text):
            self._constraint(s, m)
        elif m := re.match(rf"CREATE UNIQUE INDEX ({ID}) ON (?:ONLY )?({QNAME}) (.*)", text):
            if k := re.fullmatch(rf"USING btree {_COLUMNS}{STORAGE}", m[3]):
                self._unique[s.table(m[2]), tuple(s.names(k[1]))] = "UNIQUE"
            else:
                self.unproven.add(f"unique index {shown(s.name(m[1]))}")
        elif m := re.match(rf"ALTER TABLE (?:ONLY )?{QNAME} ATTACH PARTITION ({QNAME}) ", text):
            self.unproven.add(f"partition {shown_table(s.table(m[1]))}")
        elif m := re.match(rf"REFRESH MATERIALIZED VIEW ({QNAME})", text):
            self.unproven.add(f"materialized view {shown_table(s.table(m[1]))}")

    def _table(self, s: Statement, table: Table) -> None:
        body, name = s.body(), shown_table(table)
        columns = self._types[table] = {}
        # Partitions, inheritance: a key may cover rows of other tables. OF: a typed table lists no types
        if not body or " OF " in s.text.split("(")[0] or not re.fullmatch(STORAGE, body[1]):
            self.unproven.add(f"table {name}")
        for item in body[0] if body else []:
            if item.startswith("CONSTRAINT "):
                self.unproven.add(f"constraint of {name}")
            elif c := re.fullmatch(rf"({ID}) (.+)", item):
                exact = _EXACT.match(c[2])
                columns[s.name(c[1])] = exact[0] if exact else ""
                if d := re.search(rf" DEFAULT {_NEXTVAL}(?= |$)", c[2]):
                    self._defaults[table, (s.name(c[1]),)] = regclass(s.literal(d[1]))

    def _constraint(self, s: Statement, m: re.Match[str]) -> None:
        table, name, rule = s.table(m[1]), s.name(m[2]), m[3]
        if k := re.fullmatch(rf"(PRIMARY KEY|UNIQUE) {_COLUMNS}{STORAGE}", rule):
            self._unique[table, tuple(s.names(k[2]))] = k[1]
        elif k := re.fullmatch(
            rf"FOREIGN KEY {_COLUMNS} REFERENCES ({QNAME}) ?{_COLUMNS}(?: ON (?:UPDATE|DELETE) [A-Z ]+?)*"
            r"(?: DEFERRABLE(?: INITIALLY DEFERRED)?)?", rule,
        ):
            self._links.append(((table, tuple(s.names(k[1]))), (s.table(k[2]), tuple(s.names(k[3]))), name))
        elif not rule.endswith(("NOT VALID", "NOT ENFORCED")):  # those do not look at stored rows
            self.unproven.add(f"constraint {shown(name)} of {shown_table(table)}")

    def plan(self) -> None:
        """The structure is complete: decide which columns to collect."""
        keys = {*self._unique, *(k for a, b, _name in self._links for k in (a, b))}
        for table, columns in sorted(keys):
            if all(self._types.get(table, {}).get(c) for c in columns):
                self._stores[table, columns] = len(self._stores)
            else:
                self.unproven.add(f"key {_show((table, columns))}")
        for number in self._stores.values():
            self._db.execute(f"CREATE TABLE k{number} (key BLOB PRIMARY KEY) WITHOUT ROWID")
        self._rows = dict.fromkeys(self._stores, 0)

    # ---------------- Rows ----------------
    def copy(self, table: Table, names: list[str]) -> None:
        """COPY <table> (<names>) begins."""
        self._flush()
        self._width = len(names)
        self._active = []
        for key in self._stores:
            if key[0] == table:
                if set(key[1]) <= set(names):
                    self._active.append((key, [names.index(c) for c in key[1]], []))
                else:
                    self.unproven.add(f"key {_show(key)}")

    def row(self, line: bytes) -> None:
        if not self._active:
            return
        fields = line.rstrip(b"\n").split(b"\t")
        if len(fields) != self._width:
            raise Unreadable("a row has a wrong number of columns")
        for key, positions, batch in self._active:
            values = [fields[i] for i in positions]
            if rb"\N" not in values:  # NULL: neither a duplicate nor a reference
                batch.append((b"\t".join(values),))
                if len(batch) >= BATCH:
                    self._store(key, batch)

    def _store(self, key: Key, batch: list[tuple[bytes]]) -> None:
        self._db.executemany(f"INSERT OR IGNORE INTO k{self._stores[key]} VALUES (?)", batch)
        self._rows[key] += len(batch)
        batch.clear()

    def _flush(self) -> None:
        for key, _positions, batch in self._active:
            self._store(key, batch)

    def other(self, s: Statement) -> None:
        """A statement of the full text. Only a real call of setval sets a counter, not the text of a comment."""
        if s.text.startswith("SELECT pg_catalog.setval("):
            m = re.fullmatch(rf"SELECT pg_catalog\.setval\(({LITERAL}), (-?\d+), (true|false)\)", s.text)
            name = regclass(s.literal(m[1])) if m else None
            if not m or name not in self._sequences:
                raise Unreadable("unreadable value of a sequence")
            sequence = self._sequences[name]
            sequence.last, sequence.called = int(m[2]), m[3] == "true"

    # ---------------- Result ----------------
    def _count(self, query: str, *args: int) -> int:
        return int(self._db.execute(query, args).fetchone()[0])

    def key_problems(self) -> Iterator[str]:
        self._flush()
        for key, kind in self._unique.items():
            if key in self._stores:
                if repeated := self._rows[key] - self._count(f"SELECT count(*) FROM k{self._stores[key]}"):
                    yield f"{_show(key)}: {repeated} row(s) repeat a {kind} value"
        for source, target, name in self._links:
            if source in self._stores and target in self._stores:
                a, b = f"k{self._stores[source]}", f"k{self._stores[target]}"
                if lost := self._count(f"SELECT count(*) FROM {a} WHERE key NOT IN (SELECT key FROM {b})"):
                    yield f"{_show(source)}: {lost} value(s) absent from {_show(target)}, constraint {shown(name)}"

    def counter_problems(self) -> tuple[list[str], list[str]]:
        """(the next write of the application fails or will fail, worth knowing)"""
        self._flush()
        problems, notes = [], []
        for table, column in generated_columns():
            key = (("public", table), (column,))
            if key[0] not in self._types:
                continue  # not in this version of the schema
            where, name = f"{table}.{column}", self._defaults.get(key)
            sequence = self._sequences.get(name) if name else None
            if not name or not sequence:
                problems.append(f"{where} has no readable sequence")
                continue
            counter = shown_table(name)
            if sequence.owner and sequence.owner != key:
                problems.append(f"{where} takes numbers from {counter}, which belongs to {_show(sequence.owner)}")
                continue
            if not sequence.owner:
                notes.append(f"{counter} is not owned by {where}")
            following = sequence.following(self._types[key[0]][column])
            if not following:
                problems.append(f"{counter} of {where} is exhausted")
                continue
            value, end = following
            if key not in self._stores:
                self.unproven.add(f"numbers of {where}")
                continue
            taken = self._count(
                f"SELECT count(*) FROM (SELECT CAST(CAST(key AS TEXT) AS INTEGER) AS v FROM k{self._stores[key]})"
                " WHERE v BETWEEN ? AND ? AND (v - ?) % ? = 0", min(value, end), max(value, end), value, abs(sequence.step),
            )
            if taken:
                problems.append(f"{counter} of {where} is behind the stored rows, it will repeat {taken} used number(s)")
            elif (left := (end - value) // sequence.step + 1) < FEW_LEFT:
                notes.append(f"{counter} of {where} is almost exhausted, numbers left: {left}")
        return problems, notes


def _show(key: Key) -> str:
    return f"{shown_table(key[0])} ({', '.join(map(shown, key[1]))})"


def read_structure(lines: Iterable[bytes]) -> PgData:
    data = PgData()
    for item in read_script(lines):
        if isinstance(item, Copy):
            raise Unreadable("rows where only the structure was expected")
        if isinstance(item, Statement):
            data.structure(item)
    data.plan()
    return data
