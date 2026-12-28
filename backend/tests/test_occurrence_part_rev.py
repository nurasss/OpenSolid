"""A partRev that is not a whole number is refused, not rounded and not a 500 (SLD-OCC-500)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from test_confirmed_face import H

ASM = "/v1/artifacts/asm_plates_01"
OCCS = "/v1/assemblies/asm_plates_01/occurrences"


@pytest.mark.parametrize("value", [None, "x", "", [], {}, 1.5, 1.0, True, -1, 10**30], ids=repr)
def test_a_bad_part_revision_writes_nothing(client_ctx: tuple[TestClient, Path], value: Any) -> None:
    client, _ = client_ctx
    before = client.get(ASM, headers=H).json()
    occ = before["snapshot"]["occurrences"][0]
    for answer in (
        client.post(OCCS, headers=H, json={"partId": occ["partId"], "partRev": value}),
        client.patch(f"{OCCS}/{occ['occurrenceId']}", headers=H, json={"partRev": value}),
    ):
        assert answer.status_code == 422, answer.text
        assert answer.json()["code"] == "INVALID_PART_REVISION"
    assert client.get(ASM, headers=H).json()["snapshot"] == before["snapshot"]
