"""Without a faceRef a contour is confirmed only when there is a single face it can mean (SLD-CONTOUR-DEFAULT)."""

from __future__ import annotations

from pathlib import Path

from fastapi.testclient import TestClient
from test_confirmed_face import H, _rect
from test_exact_geometry import PART, _f
from test_mate_refs import Bench

CONFIRM = "/v1/parts/part_plate_01/confirm-contour"
ONE = [_f("base", None, _rect(0, 0, 60, 40), "extrude", distance=12.0)]
# A step: two faces look up, at different heights
TWO = [*ONE, _f("step", "base", _rect(0, 0, 20, 40), "cut", depth=4.0, throughAll=False)]


def test_a_single_candidate_is_confirmed(client_ctx: tuple[TestClient, Path]) -> None:
    client, _ = client_ctx
    Bench(client).save_part(ONE)
    assert client.post(CONFIRM, headers=H, json={}).status_code == 200


def test_two_candidates_need_a_selection_and_nothing_is_written(client_ctx: tuple[TestClient, Path]) -> None:
    client, _ = client_ctx
    Bench(client).save_part(TWO)
    answer = client.post(CONFIRM, headers=H, json={})
    assert answer.status_code == 422, answer.text
    assert answer.json()["code"] == "FACE_NOT_SELECTED"
    stored = client.get(PART, headers=H).json()
    assert not stored.get("confirmedContourHash") and not stored.get("confirmedContourFaceRef")
    assert client.post("/v1/parts/part_plate_01/export/dxf", headers=H).status_code == 422
