"""A request that cannot be read is refused with a reason, never with 500, and writes nothing (SLD-INPUT-500, D3)."""

from __future__ import annotations

from typing import Any

import pytest
from fastapi.testclient import TestClient
from test_routes_x26_to_x34 import ROUTE_CASES, _envelope

import app.main as app_main

ADMIN = {"X-Org-Id": "org_alpha", "X-User-Id": "usr_admin", "X-User-Role": "admin", "X-Can-Export": "true"}
PART, ASM, PROJECT = "part_plate_01", "asm_plates_01", "proj_opensolid_demo"
JSON = {**ADMIN, "Content-Type": "application/json"}


@pytest.fixture()
def raw(client_ctx):
    with TestClient(app_main.app, raise_server_exceptions=False) as client:
        yield client


def _refused(response: Any, status: int = 422) -> None:
    assert response.status_code == status, response.text[:300]
    assert response.headers["content-type"].startswith("application/problem+json")
    assert response.json()["code"] and response.json()["allowedAction"]


@pytest.mark.parametrize(
    "value",
    ["NaN", "Infinity", "-Infinity", "1e999", "9" * 100, '"a\\u0000b"', '"\\ud800"', "[" * 200 + "]" * 200, "{", "[" * 100000],
)
def test_what_is_not_json_is_refused_before_it_is_stored(raw, value: str) -> None:
    before = raw.get(f"/v1/artifacts/{ASM}", headers=ADMIN).json()
    body = '{"snapshot": {"occurrences": [], "mates": [], "note": %s}}' % value
    _refused(raw.post(f"/v1/artifacts/{ASM}/revisions", headers=JSON, content=body))
    assert raw.get(f"/v1/artifacts/{ASM}", headers=ADMIN).json() == before


FEATURE = {"featureId": "f", "kind": "extrude", "parentIds": [], "parameters": {}}
OCC = {"occurrenceId": "o", "partId": PART, "partRev": 1, "transform": {"tx": 1}}


@pytest.mark.parametrize(
    "path,body",
    [
        (f"/v1/artifacts/{PART}/revisions", {"snapshot": None}),
        (f"/v1/artifacts/{PART}/revisions", {"snapshot": {"features": 5}}),
        (f"/v1/artifacts/{PART}/revisions", {"snapshot": {"features": [{**FEATURE, "featureId": None}]}}),
        (f"/v1/artifacts/{PART}/revisions", {"snapshot": {"features": [{**FEATURE, "parentIds": "x"}]}}),
        (f"/v1/artifacts/{PART}/revisions", {"snapshot": {"features": [{**FEATURE, "sketchId": [1]}]}}),
        (f"/v1/artifacts/{PART}/revisions", {"snapshot": {"features": [FEATURE, FEATURE]}}),
        (f"/v1/artifacts/{PART}/revisions", {"snapshot": {"features": [{**FEATURE, "parentIds": ["x"]}]}}),
        (f"/v1/artifacts/{PART}/revisions", {"snapshot": {"features": [{**FEATURE, "parentIds": ["f"]}]}}),
        (f"/v1/artifacts/{ASM}/revisions", {"snapshot": {"occurrences": [{**OCC, "partRev": -5}]}}),
        (f"/v1/artifacts/{ASM}/revisions", {"snapshot": {"occurrences": [{**OCC, "transform": {"tx": "a"}}]}}),
        (f"/v1/projects/{PROJECT}/artifacts", {"kind": "part", "snapshot": [1]}),
        (f"/v1/projects/{PROJECT}/artifacts", {"kind": "part", "title": "x" * 300}),
        ("/v1/sketches/solve", {"points": []}),
        ("/v1/sketches/solve", {"points": {"p": {"x": "a", "y": 0}}}),
        ("/v1/sketches/solve", {"points": {"p": {"x": 0, "y": 0}}, "lines": {"l": {"p1": "p", "p2": "none"}}}),
        ("/v1/sketches/solve", {"points": {"p": {"x": 0, "y": 0}}, "constraints": [{"id": "c", "kind": "distance", "entityIds": ["p"], "value": 1}]}),
        (f"/v1/parts/{PART}/rebuild", {"features": [FEATURE], "expectedRev": 10**12}),
        (f"/v1/assemblies/{ASM}/solve", {"occurrences": [{**OCC, "partId": []}], "mates": []}),
        (f"/v1/assemblies/{ASM}/section", {"occurrences": None}),
        (f"/v1/assemblies/{ASM}/section", {"occurrences": [{**OCC, "transform": 5}]}),
        (f"/v1/assemblies/{ASM}/section", {"planeNormal": [0, 0, 0]}),
        (f"/v1/assemblies/{ASM}/occurrences", {"partId": PART, "transform": {"tx": None}}),
        (f"/v1/artifacts/{PART}/status", {}),
        (f"/v1/artifacts/{PART}/impact/decide", {}),
        (f"/v1/artifacts/{PART}/comments", {}),
    ],
)
def test_wrong_types_and_missing_fields(raw, path: str, body: dict[str, Any]) -> None:
    _refused(raw.post(path, headers=ADMIN, json=body))


def test_a_revision_number_that_does_not_fit(raw) -> None:
    big = "9" * 20
    for path in (f"/v1/artifacts/{PART}?rev={big}", f"/v1/artifacts/{PART}/impact?base_rev={big}&new_rev=1"):
        _refused(raw.get(path, headers=ADMIN))


BAD_PAYLOADS = {
    "X26": [{"value": None}, {"value": True}, {"value": "1"}, {"parameter": ""}, {"unit": 5}],
    "X27": [{"volumeMm3": "x"}, {"surfaceAreaMm2": -1}, {"materialCode": None}],
    "X32": [{"innerLoops": None}, {"outerLoop": []}, {"outerLoop": [["a", 1]]}, {"thicknessMm": 0}],
    "X33": [{"views": []}, {"edgeRefs": None}, {"scale": None}],
    "X34": [
        {"lines": []}, {"lines": [1]}, {"lines": [{"article": "P", "quantity": -5}]},
        {"lines": [{"article": "P", "quantity": 1.5}]}, {"lines": [{"quantity": 1}]},
    ],
}


@pytest.mark.parametrize("case", ROUTE_CASES, ids=lambda c: c[0])
def test_wrong_payloads_of_the_routes(raw, case: Any) -> None:
    route, source, target, kind, payload = case
    count = len(raw.get("/v1/transfers", headers=ADMIN).json())
    for bad in BAD_PAYLOADS[route]:
        env = _envelope(source, target, kind, {**payload, **bad}, artifact_id="outside")
        _refused(raw.post("/v1/transfers", headers=ADMIN, json=env))
    assert len(raw.get("/v1/transfers", headers=ADMIN).json()) == count


def test_an_accepted_parameter_does_not_claim_a_draft(raw) -> None:
    """D10: nothing is changed in the part, so the answer must not say that a draft was made."""
    _, source, target, kind, payload = next(c for c in ROUTE_CASES if c[0] == "X26")
    before = raw.get(f"/v1/artifacts/{PART}", headers=ADMIN).json()
    made = raw.post("/v1/transfers", headers=ADMIN, json=_envelope(source, target, kind, payload, artifact_id="sheet")).json()
    result = raw.post(f"/v1/transfers/{made['transferId']}/accept", headers=ADMIN).json()["resultRef"]
    assert (result["applied"], result["draftCreated"], result["manualEntryRequired"]) == (False, False, True)
    assert result["proposedValueMm"] == made["payload"]["proposedValueMm"]
    after = raw.get(f"/v1/artifacts/{PART}", headers=ADMIN).json()
    assert {k: after[k] for k in ("rev", "snapshot", "snapshotVersion")} == {k: before[k] for k in ("rev", "snapshot", "snapshotVersion")}
