"""An occurrence without partId is refused, not a server error (SLD-UI-REST)."""

from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

HEADERS = {"X-Org-Id": "org_alpha", "X-User-Id": "usr_admin"}


@pytest.mark.parametrize("payload", [{}, {"partId": ""}, {"partId": None, "partRev": 1}])
def test_occurrence_without_a_part_is_422_and_writes_nothing(
    client_ctx: tuple[TestClient, Path], payload: dict[str, object]
) -> None:
    client, _ = client_ctx
    before = client.get("/v1/artifacts/asm_plates_01", headers=HEADERS)
    assert before.status_code == 200, before.text
    answer = client.post("/v1/assemblies/asm_plates_01/occurrences", json=payload, headers=HEADERS)
    assert answer.status_code == 422, answer.text
    assert answer.json()["code"] == "INVALID_PAYLOAD"
    assert client.get("/v1/artifacts/asm_plates_01", headers=HEADERS).json() == before.json()
