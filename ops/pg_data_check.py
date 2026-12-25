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

from schema_check import _HEADER, _ID, _STORAGE, _name, _names, generated_columns

_QNAME = rf"{_ID}\.{_ID}"
_COLUMNS = rf"\(({_ID}(?:, {_ID})*)\)"
# Two values of these types are equal exactly when their COPY text is. Not so for numeric, char(n), citext, COLLATE...
_EXACT = re.compile(
    r"(?:smallint|integer|bigint|boolean|uuid|date|text|character varying(?:\(\d+\))?"
    r"|timestamp(?:\(\d\))? with(?:out)? time zone)(?= DEFAULT | CONSTRAINT | NOT NULL|$)"
)
_LIMITS = {"smallint": 2**15 - 1, "integer": 2**31 - 1, "bigint": 2**63 - 1}
_NEXTVAL = r"nextval\('((?:[^']|'')+)'::regclass\)"
FEW_LEFT = 1000  # one export or revision takes several numbers of audit_logs
BATCH = 5000

Key = tuple[str, tuple[str, ...]]  # table, columns


class Unreadable(ValueError):
    """The text is not what pg_dump writes. The message never quotes it."""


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


def _literal(raw: str) -> str:
    return raw.replace("''", "'")


class PgData:
    """Feed the text of `pg_restore --schema-only`, call plan(), then feed the full text, then ask for problems."""

    def __init__(self) -> None:
        self.unproven: set[str] = set()
        self._entry: tuple[str, str, list[str]] | None = None
        self._types: dict[str, dict[str, str]] = {}
        self._defaults: dict[Key, str] = {}  # column -> text of the sequence name
        self._sequences: dict[str, Sequence] = {}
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
    def feed_schema(self, raw: bytes) -> None:
        line = raw.decode("utf-8", "replace")
        if m := _HEADER.fullmatch(line):
            self._finish()
            self._entry = (m[2], m[1], [])
        elif self._entry:
            self._entry[2].append(line)

    def _finish(self) -> None:
        if not self._entry:
            return
        kind, name, lines = self._entry
        self._entry, text = None, "".join(lines)
        if kind == "TABLE":
            self._table(name, text)
        elif kind in ("SEQUENCE", "DEFAULT"):
            self._counter(text)
        elif kind == "SEQUENCE OWNED BY":
            if m := re.search(rf"^ALTER SEQUENCE ({_QNAME}) OWNED BY ({_QNAME})\.({_ID});$", text, re.M):
                if m[1] in self._sequences:
                    self._sequences[m[1]].owner = (m[2], (_name(m[3]),))
        elif kind in ("CONSTRAINT", "FK CONSTRAINT", "CHECK CONSTRAINT"):
            self._constraint(name, text)
        elif kind == "INDEX":
            m = re.search(rf"^CREATE UNIQUE INDEX {_ID} ON (?:ONLY )?({_QNAME}) (.*?);$", text, re.S | re.M)
            if m and (k := re.fullmatch(rf"USING btree {_COLUMNS}{_STORAGE}", m[2])):
                self._unique[m[1], tuple(_names(k[1]))] = "UNIQUE"
            elif "CREATE UNIQUE INDEX" in text:
                self.unproven.add(f"unique index {name}")
        elif kind in ("TABLE ATTACH", "MATERIALIZED VIEW DATA"):
            self.unproven.add(f"{kind.lower()} {name}")

    def _table(self, name: str, text: str) -> None:
        m = re.search(rf"^CREATE (?:\w+ )?TABLE ({_QNAME}) \(\n(.*?)^\)(.*?);$", text, re.S | re.M)
        if not m:
            self.unproven.add(f"table {name}")
            return
        columns = self._types[m[1]] = {}
        if not re.fullmatch(_STORAGE, m[3]):  # partitions, inheritance: a key may cover rows of other tables
            self.unproven.add(f"table {name}")
        for line in m[2].splitlines():
            line = line.strip().removesuffix(",")
            if line.startswith("CONSTRAINT "):
                self.unproven.add(f"constraint of {name}")
            elif c := re.match(rf"({_ID}) (.+)", line):
                exact = _EXACT.match(c[2])
                columns[_name(c[1])] = exact[0] if exact else ""
                if d := re.search(rf" DEFAULT {_NEXTVAL}(?= |$)", c[2]):
                    self._defaults[m[1], (_name(c[1]),)] = _literal(d[1])

    def _counter(self, text: str) -> None:
        if m := re.search(rf"^CREATE (?:UNLOGGED )?SEQUENCE ({_QNAME})(.*?);$", text, re.S | re.M):
            self._sequences[m[1]] = Sequence.parse(m[2])
        elif m := re.search(
            rf"^ALTER TABLE (?:ONLY )?({_QNAME}) ALTER COLUMN ({_ID}) ADD GENERATED (?:ALWAYS|BY DEFAULT) AS IDENTITY"
            rf" \(\s*SEQUENCE NAME ({_QNAME})(.*?)\);$", text, re.S | re.M,
        ):
            column = (m[1], (_name(m[2]),))
            kind = self._types.get(m[1], {}).get(_name(m[2]), "")
            self._sequences[m[3]] = Sequence.parse(m[4], kind if kind in _LIMITS else "bigint")
            self._sequences[m[3]].owner, self._defaults[column] = column, m[3]
        elif m := re.search(
            rf"^ALTER TABLE (?:ONLY )?({_QNAME}) ALTER COLUMN ({_ID}) SET DEFAULT {_NEXTVAL};$", text, re.M
        ):
            self._defaults[m[1], (_name(m[2]),)] = _literal(m[3])

    def _constraint(self, name: str, text: str) -> None:
        m = re.search(rf"^ALTER TABLE (?:ONLY )?({_QNAME})\s+ADD CONSTRAINT ({_ID}) (.*?);$", text, re.S | re.M)
        if m and (k := re.fullmatch(rf"(PRIMARY KEY|UNIQUE) {_COLUMNS}{_STORAGE}", m[3])):
            self._unique[m[1], tuple(_names(k[2]))] = k[1]
        elif m and (k := re.fullmatch(
            rf"FOREIGN KEY {_COLUMNS} REFERENCES ({_QNAME}){_COLUMNS}(?: ON (?:UPDATE|DELETE) [A-Z ]+?)*"
            r"(?: DEFERRABLE(?: INITIALLY DEFERRED)?)?", m[3],
        )):
            self._links.append(((m[1], tuple(_names(k[1]))), (k[2], tuple(_names(k[3]))), _name(m[2])))
        elif not m or not m[3].endswith(("NOT VALID", "NOT ENFORCED")):  # those do not look at stored rows
            self.unproven.add(f"constraint {name}")

    def plan(self) -> None:
        """The structure is complete: decide which columns to collect."""
        self._finish()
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
    def copy(self, table: str, columns: str) -> None:
        """COPY <table> (<columns>) begins."""
        self._flush()
        names = _names(columns)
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

    def other(self, raw: bytes) -> None:
        """A line outside of table data. Only the SEQUENCE SET entry sets a counter, not the text of a function."""
        line = raw.decode("utf-8", "replace")
        if m := _HEADER.fullmatch(line):
            self._entry = (m[2], m[1], [])
        elif self._entry and self._entry[0] == "SEQUENCE SET" and line.startswith("SELECT "):
            m = re.fullmatch(r"SELECT pg_catalog\.setval\('((?:[^']|'')+)', (-?\d+), (true|false)\);\n", line)
            if not m or _literal(m[1]) not in self._sequences:
                raise Unreadable(f"unreadable value of sequence {self._entry[1]}")
            sequence = self._sequences[_literal(m[1])]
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
                    yield f"{_show(source)}: {lost} value(s) absent from {_show(target)}, constraint {name}"

    def counter_problems(self) -> tuple[list[str], list[str]]:
        """(the next write of the application fails or will fail, worth knowing)"""
        self._flush()
        problems, notes = [], []
        for table, column in generated_columns():
            key = (f"public.{table}", (column,))
            if key[0] not in self._types:
                continue  # not in this version of the schema
            where, name = f"{table}.{column}", self._defaults.get(key, "")
            sequence = self._sequences.get(name)
            if not sequence:
                problems.append(f"{where} has no readable sequence")
                continue
            shown = name.removeprefix("public.")
            if sequence.owner and sequence.owner != key:
                problems.append(f"{where} takes numbers from {shown}, which belongs to {_show(sequence.owner)}")
                continue
            if not sequence.owner:
                notes.append(f"{shown} is not owned by {where}")
            following = sequence.following(self._types[key[0]][column])
            if not following:
                problems.append(f"{shown} of {where} is exhausted")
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
                problems.append(f"{shown} of {where} is behind the stored rows, it will repeat {taken} used number(s)")
            elif (left := (end - value) // sequence.step + 1) < FEW_LEFT:
                notes.append(f"{shown} of {where} is almost exhausted, numbers left: {left}")
        return problems, notes


def _show(key: Key) -> str:
    return f"{key[0].removeprefix('public.')} ({', '.join(key[1])})"


def read_structure(lines: Iterable[bytes]) -> PgData:
    data = PgData()
    for line in lines:
        data.feed_schema(line)
    data.plan()
    return data
