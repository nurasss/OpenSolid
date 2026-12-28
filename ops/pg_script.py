"""Splits the SQL text that pg_restore makes of an archive into statements and table rows (OPS-12). Standard library only.

A comment on an object, a default, the body of a function or a stored row may contain any text, also one that looks like
the output of pg_dump. So nothing is searched for in the raw text: it is read the way the server and psql read it, and the
structure is taken only from the statements that a restore would really execute. The `-- Name: ...` headers are not used.
"""

from __future__ import annotations

import codecs
import re
from collections.abc import Iterable, Iterator
from dataclasses import dataclass, field

Table = tuple[str, str]  # schema, name: exactly as in the catalog, without quotes


class Unreadable(ValueError):
    """The text is not what pg_dump writes. The message never quotes it."""


# After masking a quoted name is "<number>" and a literal is '<number>', so these patterns cannot meet foreign text
ID = r'(?:"\d+"|[^\W\d][\w$]*)'
QNAME = rf"{ID}\.{ID}"
LITERAL = r"'\d+'"

_TOKEN = re.compile(
    r"(?P<space>\s+)|(?P<comment>--[^\n]*)|(?P<block>/\*)|(?P<escaped>[eE]')|(?P<quote>')|(?P<name>\")"
    r"|(?P<dollar>\$(?:[^\W\d]\w*)?\$)|(?P<word>[^\W\d][\w$]*)|(?P<other>\d[\w.$]*|.)", re.S,
)
_ENDS = {
    "quote": re.compile(r"[^']*+(?:''[^']*+)*+'"),
    "escaped": re.compile(r"[^'\\]*+(?:(?:''|\\.)[^'\\]*+)*+'", re.S),
    "name": re.compile(r'[^"]*+(?:""[^"]*+)*+"'),
}
_ROUTINE = re.compile(r"CREATE (?:OR REPLACE )?(?:FUNCTION|PROCEDURE) ")
_ENTRY = re.compile(r"-- TOC entry (\d+) \(class ")
# PostgreSQL names of encodings that Python writes in another way. LATIN1..10, EUC_JP and others are the same
_CODECS = {"KOI8R": "koi8-r", "KOI8U": "koi8-u", "SQL_ASCII": "", "EUC_TW": "", "MULE_INTERNAL": ""}


@dataclass
class Statement:
    """`text`: one line, single spaces, no comments, without the final semicolon, names and literals masked."""

    text: str
    parts: list[str] = field(default_factory=list)

    def name(self, raw: str) -> str:
        return self.parts[int(raw[1:-1])] if raw.startswith('"') else raw

    def names(self, raw: str) -> list[str]:
        return [self.name(m) for m in re.findall(ID, raw)]

    def table(self, raw: str) -> Table:
        schema, name = self.names(raw)
        return schema, name

    def literal(self, raw: str) -> str:
        return self.parts[int(raw[1:-1])]

    def body(self) -> tuple[list[str], str] | None:
        """Items of the first top-level (...) and the text after it."""
        items, depth, start = [], 0, 0
        for m in re.finditer(r"[(),]", self.text):
            if m[0] == "(":
                depth += 1
                if depth == 1:
                    start = m.end()
            elif m[0] == ")":
                depth -= 1
            if depth == (0 if m[0] == ")" else 1) and m[0] != "(":
                items.append(self.text[start:m.start()].strip())
                start = m.end()
                if m[0] == ")":
                    return [i for i in items if i], self.text[start:]
        return None


class Copy(Statement):
    """COPY ... FROM stdin. Its rows follow as bytes."""

    def target(self) -> tuple[Table, list[str]]:
        m = re.fullmatch(rf"COPY ({QNAME}) (?:\(({ID}(?:, {ID})*)\) )?FROM stdin", self.text)
        if not m:
            raise Unreadable("unreadable COPY statement")
        return self.table(m[1]), self.names(m[2] or "")  # a table may have no columns to copy


def regclass(text: str) -> Table | None:
    """The value of 'public."Some name"'::regclass."""
    m = re.fullmatch(r'("(?:[^"]|"")+"|[^\W\d][\w$]*)\.("(?:[^"]|"")+"|[^\W\d][\w$]*)', text)
    if not m:
        return None
    schema, name = (p[1:-1].replace('""', '"') if p.startswith('"') else p for p in m.groups())
    return schema, name


def shown(name: str) -> str:
    """A name of the catalog for a message: quoted if unusual, always on one line."""
    return name if re.fullmatch(r"[^\W\d][\w$]*", name) else '"' + one_line(name).replace('"', '""') + '"'


def shown_table(table: Table) -> str:
    return shown(table[1]) if table[0] == "public" else f"{shown(table[0])}.{shown(table[1])}"


def one_line(text: str) -> str:
    return re.sub(r"[\x00-\x1f\x7f-\x9f\u2028\u2029]", "?", text)


class Reader:
    """feed() every line in order, then close(). `entry` is the number of the current entry in `pg_restore --verbose`."""

    def __init__(self) -> None:
        self.entry = ""
        self._encoding, self._errors = "utf-8", "surrogateescape"
        self._backslash = False  # standard_conforming_strings = off
        self._copying = False
        self._start()

    def _start(self) -> None:
        self._text: list[str] = []
        self._parts: list[str] = []
        self._inside = ""  # kind of the unfinished token
        self._tag = ""
        self._token: list[str] = []
        self._depth = self._block = self._nested = 0
        self._previous = ""

    def feed(self, line: bytes) -> Iterator[Statement | bytes]:
        if self._copying:
            if line == b"\\.\n":
                self._copying = False
            else:
                if self._errors == "strict":
                    line.decode()
                yield line
            return
        text = line.decode(self._encoding, self._errors)
        if not self._text and not self._inside and text.startswith("\\"):
            return  # \restrict and \unrestrict of psql
        at = 0
        while at < len(text):
            if self._inside:
                at = self._finish_token(text, at)
                continue
            m = _TOKEN.match(text, at)
            assert m
            at = m.end()
            kind, value = str(m.lastgroup), m[0]
            if kind == "other" and value == ";" and not self._depth and not self._nested:
                yield self._statement()
            elif kind == "comment":
                if not self._text and (e := _ENTRY.match(value)):
                    self.entry = e[1]
                self._space()
            elif kind == "space":
                self._space()
            elif kind in ("block", "escaped", "quote", "name", "dollar"):
                self._inside, self._tag = kind, value
                self._block = kind == "block"
                if kind == "quote" and self._backslash:
                    self._inside = "escaped"
            else:
                self._word(value)

    def close(self) -> None:
        if self._copying or self._inside or "".join(self._text).strip():
            raise Unreadable("the text ends inside a statement or a table")

    def _space(self) -> None:
        if self._text and self._text[-1] != " ":
            self._text.append(" ")

    def _word(self, value: str) -> None:
        self._text.append(value)
        if value == "(":
            self._depth += 1
        elif value == ")":
            self._depth -= 1
        # The body of a routine in standard SQL holds statements with their own semicolons
        elif value == "ATOMIC" and self._previous == "BEGIN" and not self._depth and _ROUTINE.match("".join(self._text)):
            self._nested = 1
        elif self._nested and value == "CASE":
            self._nested += 1
        elif self._nested and value == "END":
            self._nested -= 1
        self._previous = value

    def _finish_token(self, text: str, at: int) -> int:
        kind = self._inside
        if kind == "block":  # nested, as in PostgreSQL
            m = re.compile(r"/\*|\*/").search(text, at)
            if not m:
                return len(text)
            self._block += 1 if m[0] == "/*" else -1
            if not self._block:
                self._inside = ""
                self._space()
            return m.end()
        if kind == "dollar":
            end = text.find(self._tag, at)
            stop = end + len(self._tag) if end >= 0 else -1
        else:
            m = _ENDS[kind].match(text, at)
            end, stop = (m.end() - 1, m.end()) if m else (-1, -1)
        if stop < 0:
            self._token.append(text[at:])
            return len(text)
        value = "".join([*self._token, text[at:end]])
        if kind == "name":
            value = value.replace('""', '"')
        elif kind in ("quote", "escaped"):
            value = value.replace("''", "'")
            if kind == "escaped":  # the server only doubles backslashes here, other escapes do not matter for names
                value = re.sub(r"\\(\W)", r"\1", value)
        mark = '"' if kind == "name" else "'"
        self._text.append(f"{mark}{len(self._parts)}{mark}")
        self._parts.append(value)
        self._token, self._inside, self._previous = [], "", ""
        return stop

    def _statement(self) -> Statement:
        text, parts = "".join(self._text).strip(), self._parts
        self._start()
        if re.match(r"COPY .* FROM stdin$", text):
            self._copying = True
            return Copy(text, parts)
        if m := re.fullmatch(r"SET (client_encoding|standard_conforming_strings) = (?:'(\d+)'|(on|off))", text):
            value = parts[int(m[2])] if m[2] else m[3]
            if m[1] == "client_encoding":
                self._encode(value)
            else:
                self._backslash = value == "off"
        return Statement(text, parts)

    def _encode(self, name: str) -> None:
        if name == "UTF8":
            self._errors = "strict"  # damaged text is often not valid UTF-8
            return
        try:
            self._encoding = codecs.lookup(_CODECS.get(name, re.sub(r"^WIN(?=\d)", "cp", name))).name
        except LookupError:  # names outside of ASCII then differ from the catalog, which is never taken for success
            self._encoding = "utf-8"


def read_script(lines: Iterable[bytes]) -> Iterator[Statement | bytes]:
    reader = Reader()
    for line in lines:
        yield from reader.feed(line)
    reader.close()
