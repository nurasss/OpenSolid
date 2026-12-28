"""Can the rows of a PostgreSQL archive be restored, and can the application go on writing after that (OPS-12).

Standard library only, no server: the input is the SQL text that pg_restore makes of the archive.
- Keys: rows that violate a PRIMARY KEY, UNIQUE or FOREIGN KEY of the archive itself. pg_dump copies such rows
  without a word, and pg_restore then fails on the constraint.
- Counters: the sequence behind every automatic number of the released schema must be able to give out at least MIN_LEFT
  different free numbers and must not come back to a used one, also not after CYCLE.
Whatever cannot be decided from the text goes to `unproven`, it is never silently taken as good.
Messages contain names and numbers of rows, never stored values.
"""

from __future__ import annotations

import re
import sqlite3
from collections import Counter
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
MIN_LEFT = 2  # numbers every column must still get, fewer is a failure
FEW_LEFT = 1000  # fewer is worth a note: one export or revision takes several numbers of audit_logs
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

    def laps(self, column_kind: str) -> list[tuple[int, int]]:
        """Numbers that will be given out, as (first, last) with the step between them: to the end, then after CYCLE.

        Stops where a write fails (the end of the sequence or of the column type) or the sequence repeats its own numbers.
        """
        limit = _LIMITS.get(column_kind, _LIMITS["bigint"])
        up = self.step > 0
        bound, wrap = (self.high, self.low) if up else (self.low, self.high)
        value = self.last + self.step if self.called else self.last
        if not self.low <= value <= self.high:
            if not self.cycle:
                return []
            value = wrap

        def last(first: int, end: int) -> int:
            return first + (end - first) // self.step * self.step

        def lap(first: int) -> tuple[int, int]:
            return first, last(first, min(bound, limit) if up else max(bound, -limit - 1))

        if not -limit - 1 <= value <= limit:
            return []
        laps = [lap(value)]
        # A number outside of the column type stops the writes before the sequence can wrap
        if self.cycle and laps[0][1] == last(value, bound) and -limit - 1 <= wrap <= limit and wrap != value:
            # MINVALUE and MAXVALUE need not be a whole number of steps apart: the new lap may consist of other numbers.
            # If they are the same, it is only new until `value`
            laps.append((wrap, value - self.step) if (value - wrap) % self.step == 0 else lap(wrap))
        return laps


class PgData:
    """structure() of `pg_restore --schema-only`, plan(), then the full text through copy(), row(), other(), then the problems."""

    def __init__(self) -> None:
        self.unproven: set[str] = set()
        self._types: dict[Table, dict[str, str]] = {}
        self._defaults: dict[Key, Table | None] = {}  # column -> sequence
        self._sequences: dict[Table, Sequence] = {}
        self._calls: Counter[Table | None] = Counter()  # nextval in the whole structure, None: of an unknown sequence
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
        for call in re.finditer(rf"\bnextval\b(?:\(({LITERAL})::regclass\))?", text, re.I):
            self._calls[regclass(s.literal(call[1])) if call[1] else None] += 1
        if re.match(r"CREATE (?:OR REPLACE )?(?:FUNCTION|PROCEDURE) ", text):  # the body is a literal
            self._calls[None] += any("nextval" in p.lower() for p in s.parts)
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

    def _taken(self, key: Key, first: int, last: int, step: int) -> int:
        """How many stored numbers are among first, first + step, ... last.

        All values stay within 64 bits: SQLite would silently continue with rounded floating point numbers. Its % has the
        sign of the dividend, and the divisor is negative because -2**63 is a possible step and 2**63 is not a possible value.
        """
        size = abs(step)
        rest = first % size
        return self._count(
            f"SELECT count(*) FROM (SELECT CAST(CAST(key AS TEXT) AS INTEGER) AS v FROM k{self._stores[key]})"
            " WHERE v BETWEEN ? AND ? AND v % ? IN (?, ?)",
            min(first, last), max(first, last), -size, rest, rest - size,
        )

    def _is_only_source(self, name: Table, key: Key, owner: Key) -> bool:
        """The sequence `name` belongs to the column `owner`, but it is certain that it serves `key` and nothing else.

        Then only OWNED BY is wrong. In all other cases DEFAULT may have been pointed at a counter of another table.
        """
        other = self._defaults.get(owner)
        return (
            [k for k, source in self._defaults.items() if source == name] == [key]
            and self._calls[name] == 1 and not self._calls[None]  # no other default, function or rule takes numbers from it
            and other in self._sequences and other != name  # the owner has a counter, and it is another one
            and all(q.owner != key for q in self._sequences.values())  # and `key` has not left a counter of its own
        )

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
            users = [k for k, source in self._defaults.items() if source == name]
            wrong = []
            # OWNED BY only says with which column the sequence is dropped, numbers come from DEFAULT
            if not sequence.owner:
                notes.append(f"{counter} is not owned by {where}")
            elif sequence.owner != key:
                if self._is_only_source(name, key, sequence.owner):
                    notes.append(f"{counter} is used only by {where}, but belongs to {_show(sequence.owner)}")
                else:
                    wrong.append(f"{where} takes numbers from {counter}, which belongs to {_show(sequence.owner)}")
            laps = sequence.laps(self._types[key[0]][column])
            left = sum((last - first) // sequence.step + 1 for first, last in laps)
            if not left:
                wrong.append(f"{counter} of {where} is exhausted")
            elif left < (need := MIN_LEFT * len(users)):
                wrong.append(f"{counter} of {where} is almost exhausted, numbers left: {left}, needed: {need}")
            if key in self._stores:
                taken = [self._taken(key, first, last, sequence.step) for first, last in laps]
                if taken and taken[0]:
                    wrong.append(f"{counter} of {where} is behind the stored rows, it will repeat {taken[0]} used number(s)")
                if len(taken) > 1 and taken[1]:
                    wrong.append(f"{counter} of {where} has CYCLE and will come back to {taken[1]} used number(s)"
                                 f" after {(laps[0][1] - laps[0][0]) // sequence.step + 1} more")
            elif laps:
                self.unproven.add(f"numbers of {where}")
            if not wrong and left < FEW_LEFT:
                notes.append(f"{counter} of {where} is almost exhausted, numbers left: {left}")
            problems += wrong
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
