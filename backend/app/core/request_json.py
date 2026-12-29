"""One strict reading of every JSON request body, and checks of its fields (SLD-INPUT-500, API-03).

Python reads more than JSON allows: NaN, Infinity, 1e999, numbers of any length, NUL in a text. Such a value was
stored and failed later, in the database driver or when the answer was written. Here it is refused with a reason.
"""

from __future__ import annotations

import json
import math
from collections.abc import Callable
from typing import Any

from fastapi import Request, Response
from fastapi.routing import APIRoute

from app.core.errors import ProblemError

MAX_DIGITS = 64  # the fields themselves are stricter and say what they expect
MAX_REV = 2**31 - 1
MAX_DEPTH = 100


def _constant(name: str) -> float:
    raise ValueError(f"{name} is not a JSON number")


def _float(text: str) -> float:
    value = float(text)
    if not math.isfinite(value):
        raise ValueError(f"the number {text[:20]} is too large")
    return value


def _int(text: str) -> int:
    if len(text) > MAX_DIGITS:
        raise ValueError(f"the number {text[:20]}... is too large")
    return int(text)


def _check(value: Any, depth: int = 0) -> None:
    if depth > MAX_DEPTH:
        raise ValueError("the data is nested too deeply")
    if isinstance(value, str):
        if "\x00" in value:
            raise ValueError("a text contains the NUL character")
        value.encode("utf-8")  # half of a surrogate pair cannot be stored or sent back
    elif isinstance(value, dict):
        for key, item in value.items():
            _check(key, depth + 1)
            _check(item, depth + 1)
    elif isinstance(value, list):
        for item in value:
            _check(item, depth + 1)


def read_json(body: bytes) -> Any:
    try:
        value = json.loads(body, parse_constant=_constant, parse_float=_float, parse_int=_int)
        _check(value)
    except json.JSONDecodeError:
        raise
    except RecursionError:
        raise json.JSONDecodeError("the data is nested too deeply", "", 0) from None
    except ValueError as exc:
        raise json.JSONDecodeError(str(exc), "", 0) from None
    return value


class _StrictRequest(Request):
    async def json(self) -> Any:
        if not hasattr(self, "_strict_json"):
            self._strict_json = read_json(await self.body())
        return self._strict_json


class StrictRoute(APIRoute):
    """FastAPI answers 422 INVALID_SCHEMA when the body cannot be read."""

    def get_route_handler(self) -> Callable[[Request], Any]:
        handler = super().get_route_handler()

        async def strict(request: Request) -> Response:
            return await handler(_StrictRequest(request.scope, request.receive))

        return strict


def invalid(where: str, expected: str) -> ProblemError:
    return ProblemError(
        422, "INVALID_SCHEMA", "Request validation failed", f"{where}: {expected}.",
        "Correct the named field and send the request again.",
    )


def text(value: Any, where: str, limit: int = 128, *, optional: bool = False) -> str | None:
    if value is None and optional:
        return None
    if not isinstance(value, str) or not value.strip() or len(value) > limit:
        raise invalid(where, f"a text of 1 to {limit} characters is expected")
    return value


def number(value: Any, where: str, *, above: float | None = None, minimum: float | None = None) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        raise invalid(where, "a finite number is expected")
    if above is not None and value <= above:
        raise invalid(where, f"a number greater than {above:g} is expected")
    if minimum is not None and value < minimum:
        raise invalid(where, f"a number of at least {minimum:g} is expected")
    return float(value)


def whole(value: Any, where: str, *, minimum: int = 1) -> int:
    if type(value) is not int or not minimum <= value <= MAX_REV:
        raise invalid(where, f"a whole number from {minimum} is expected")
    return value


def items(value: Any, where: str, *, minimum: int = 0) -> list[Any]:
    if not isinstance(value, list) or len(value) < minimum:
        raise invalid(where, "a list is expected" if not minimum else "a list that is not empty is expected")
    return value


def record(value: Any, where: str) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise invalid(where, "an object is expected")
    return value


def check_transform(value: Any, where: str) -> None:
    if value is None:
        return
    for key, item in record(value, where).items():
        if key in ("tx", "ty", "tz", "rx", "ry", "rz"):
            number(item, f"{where}.{key}")


def check_occurrences(value: Any, where: str = "occurrences") -> list[dict[str, Any]]:
    """What the solver, the section and the BOM rely on."""
    for i, occ in enumerate(items(value, where)):
        at = f"{where}[{i}]"
        record(occ, at)
        text(occ.get("occurrenceId"), f"{at}.occurrenceId")
        text(occ.get("partId"), f"{at}.partId")
        rev = occ.get("partRev")  # earlier clients sent it as a text
        whole(int(rev) if isinstance(rev, str) and rev.isascii() and rev.isdigit() and len(rev) < 10 else rev, f"{at}.partRev")
        for key in ("article", "materialCode"):
            text(occ.get(key), f"{at}.{key}", optional=True)
        check_transform(occ.get("transform"), f"{at}.transform")
    return value


def check_snapshot(kind: str, snapshot: Any, where: str = "snapshot") -> dict[str, Any]:
    """The shape of a document before it is stored. The content of features and mates is checked by their own code."""
    record(snapshot, where)
    if kind == "part":
        ids: set[str] = set()
        for i, feature in enumerate(items(snapshot.get("features", []), f"{where}.features")):
            name = record(feature, f"{where}.features[{i}]").get("featureId")
            if isinstance(name, str) and name in ids:
                raise invalid(f"{where}.features[{i}].featureId", f"'{name[:40]}' is used twice")
            ids.add(str(name))
        record(snapshot.get("sketches", {}), f"{where}.sketches")
    elif kind == "assembly":
        check_occurrences(snapshot.get("occurrences", []), f"{where}.occurrences")
        for i, mate in enumerate(items(snapshot.get("mates", []), f"{where}.mates")):
            record(mate, f"{where}.mates[{i}]")
    return snapshot
