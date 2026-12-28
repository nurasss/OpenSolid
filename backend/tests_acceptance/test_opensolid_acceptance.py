"""Run as a separate pytest process from the OpenSolid repository root.
Uses only a temporary SQLite database and FastAPI TestClient, with no live integrations.
"""
import os
import tempfile
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

_tmp = tempfile.TemporaryDirectory(prefix="opensolid-review-")
root = Path(_tmp.name)
os.environ.update(OPENSOLID_DATA_DIR=str(root), DATABASE_URL=f"sqlite:///{root}/local.db",
                  OPENSOLID_LOCAL_MODE="true", OPENSOLID_AUTO_SEED="true")
from app.main import app
from app.db.session import Base, engine
from app.services.seed_service import make_s01_feature_dicts

ART = "/v1/artifacts/part_plate_01"
PART = "/v1/parts/part_plate_01"

@pytest.fixture
def client():
    # Refuse to reset a database other than the one created in our temporary directory.
    if engine.url.get_backend_name() != "sqlite" or Path(engine.url.database or "") != root / "local.db":
        pytest.fail("Expected the isolated SQLite test database")
    Base.metadata.drop_all(engine)
    with TestClient(app) as c:
        yield c

def add_rev2(c):
    r = c.post(ART + "/revisions", json={"snapshot":{"features":make_s01_feature_dicts(12)}},
               headers={"If-Match":'"1"', "Idempotency-Key":"qa-rev2"})
    assert r.status_code == 201 and r.json()["rev"] == 2

def test_published_body_remains_immutable(client):
    for status in ["in_review", "approved", "published"]:
        assert client.post(ART+"/status", json={"targetStatus": status}).status_code == 200
    original = client.get(ART + "?rev=1").json()
    assert original["metrics"]["volumeMm3"] == 48000
    client.post(PART + "/rebuild", json={"features":make_s01_feature_dicts(12)})
    after = client.get(ART + "?rev=1").json()
    print("Published revision 1 after rebuild:", after["metrics"]["volumeMm3"], after["status"],
          "same approval:", after["decisionSignature"] == original["decisionSignature"])
    assert after["metrics"]["volumeMm3"] == original["metrics"]["volumeMm3"]

def test_moving_cutout_invalidates_confirmed_contour(client):
    conf = client.post(PART+"/confirm-contour",json={}).json()
    features = make_s01_feature_dicts()
    features[1]["parameters"]["profile"]["x"] = 25
    assert client.post(PART+"/rebuild",json={"features":features}).status_code == 200
    d = client.get(ART).json()
    assert d["snapshot"]["features"][1]["parameters"]["profile"]["x"] == 25
    print("Hole moved by 5 mm. Stale:",d["isStale"],"old confirmation still matches:",
          conf["geometryHash"] == d["geometryHash"])
    assert d["isStale"] or not d["confirmedContourHash"] or d["confirmedContourHash"] != d["geometryHash"]

def test_all_demo_bom_revisions_resolve(client):
    bom = client.get("/v1/assemblies/asm_plates_01/bom").json()
    for row in bom["lines"]:
        r = client.get("/v1/artifacts/"+row["partId"], params={"rev":row["partRev"]})
        print("BOM revision",row["partRev"],"quantity",row["quantity"],"HTTP",r.status_code)
        assert r.status_code == 200

def test_section_honors_pinned_revisions(client):
    add_rev2(client)
    r = client.post("/v1/assemblies/asm_plates_01/section",json={"planeOrigin":[0,0,11]})
    assert r.status_code == 200
    ids = sorted(s["occurrenceId"] for s in r.json()["sections"])
    print("At z=11 mm, expect only the 12 mm plate:",ids)
    assert ids == ["occ_4"]

def test_x32_matches_reconfirmed_12mm_plate(client):
    add_rev2(client)
    conf = client.post(PART+"/confirm-contour",json={}).json()
    assert conf["loops"]["thicknessMm"] == 12
    # Sample payload mirrors the preset X32 geometry in frontend/src/App.tsx on 5bde5d3.
    payload = dict(outerLoop=[[0,0],[100,0],[100,50],[0,50]],
                   innerLoops=[[[20,20],[30,20],[30,30],[20,30]],[[70,20],[80,20],[80,30],[70,30]]],
                   thicknessMm=10,isPlanar=True,contourHash=conf["geometryHash"])
    r = client.post("/v1/transfers",json=dict(schemaVersion="1.0",eventId="evt-qa-x32",
        operationId="op-qa-x32",projectId="proj_opensolid_demo",occurredAt="2026-12-24T10:00:00Z",
        testStub=True,source=dict(app="OpenSolid",artifactId="part_plate_01",rev=2),
        target="OpenLaser",kind="FaceLoops",payload=payload))
    print("Confirmed thickness 12 mm, submitted 10 mm, proposal HTTP",r.status_code)
    if r.status_code in (409,422):
        return
    assert r.status_code == 201
    tr = r.json()
    decision = client.post("/v1/transfers/"+tr["transferId"]+"/accept",json={})
    print("Decision HTTP",decision.status_code, "payload thickness",tr["payload"]["thicknessMm"])
    assert decision.status_code in (409,422) or (decision.status_code == 200 and tr["payload"]["thicknessMm"] == 12)
