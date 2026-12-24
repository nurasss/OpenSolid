"""RC3 regression tests for R2-01..R2-04 (concurrent CAS race, stale/valid manual merge, save_copy DB metrics, diagnose_0003)."""

from __future__ import annotations

import copy
import json
import sqlite3
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from conftest import client_ctx  # noqa: F401
from test_routes_x26_to_x34 import _headers


def test_r2_01_concurrent_rebuild_same_base_only_one_wins(client_ctx) -> None:
    c, _tmp = client_ctx
    hdr = _headers(role="engineer")
    art = c.get("/v1/artifacts/part_plate_01", headers=hdr).json()
    base_rev = art["currentRev"]
    base_snap = art.get("snapshotVersion", 1)
    f1 = copy.deepcopy(art["snapshot"]["features"])
    f2 = copy.deepcopy(art["snapshot"]["features"])
    f1[0]["parameters"]["distance"] = 13
    f2[0]["parameters"]["distance"] = 14

    def do_req(feats: list, key: str) -> int:
        r = c.post(
            "/v1/parts/part_plate_01/rebuild",
            json={"features": feats, "preview": False},
            headers={
                **hdr,
                "If-Match": f'"{base_rev}"',
                "X-Snapshot-Version": str(base_snap),
                "Idempotency-Key": key,
            },
        )
        return r.status_code

    with ThreadPoolExecutor(max_workers=2) as pool:
        f_a = pool.submit(do_req, f1, "race-a")
        f_b = pool.submit(do_req, f2, "race-b")
        codes = sorted([f_a.result(), f_b.result()])

    assert codes == [200, 412], f"Expected exactly one winner (200) and one conflict (412), got {codes}"
    assert len(c.get("/v1/conflicts", headers=hdr).json()) >= 1


def test_r2_02_valid_manual_merge_computes_metrics_and_outbox_and_blocks_replay(client_ctx) -> None:
    c, tmp_dir = client_ctx
    db_file = tmp_dir / "test_opensolid.db"
    hdr = _headers(role="engineer")
    path = "/v1/artifacts/part_plate_01"
    orig = c.get(path, headers=hdr).json()["snapshot"]

    def model(h: float) -> dict:
        s = copy.deepcopy(orig)
        s["features"][0]["parameters"]["distance"] = h
        return s

    assert c.post(path + "/revisions", json={"snapshot": model(13)}, headers={**hdr, "If-Match": '"1"', "Idempotency-Key": "m-13"}).status_code == 201
    r_cfl = c.post(path + "/revisions", json={"snapshot": model(14)}, headers={**hdr, "If-Match": '"1"', "Idempotency-Key": "m-14"})
    assert r_cfl.status_code == 412
    cid = r_cfl.json()["diagnostics"]["conflictId"]

    merged = model(15)
    r_ok = c.post(
        f"/v1/conflicts/{cid}/resolve",
        json={"action": "manual_merge", "mergedSnapshot": merged},
        headers={**hdr, "If-Match": '"2"'},
    )
    assert r_ok.status_code == 200, r_ok.text
    body = r_ok.json()
    assert body["status"] == "resolved_merge"
    assert body["rev"] == 3
    assert body["geometryHash"]
    assert abs(body["metrics"]["volumeMm3"] - 72000.0) < 0.1

    with sqlite3.connect(db_file) as conn:
        row = conn.execute(
            "SELECT rev, metrics, geometry_hash FROM revisions WHERE artifact_id='part_plate_01' AND rev=3"
        ).fetchone()
        assert row is not None and row[2] == body["geometryHash"]
        assert abs(json.loads(row[1])["volumeMm3"] - 72000.0) < 0.1
        obx = conn.execute(
            "SELECT COUNT(*) FROM outbox_events WHERE topic='artifact.revision.created'"
        ).fetchone()[0]
        assert obx >= 1

    # Replay on already-resolved conflict must return 409
    r_rep = c.post(
        f"/v1/conflicts/{cid}/resolve",
        json={"action": "manual_merge", "mergedSnapshot": merged},
        headers={**hdr, "If-Match": '"2"'},
    )
    assert r_rep.status_code == 409


def test_r2_03_save_copy_persists_metrics_and_hash_in_db_before_get(client_ctx) -> None:
    c, tmp_dir = client_ctx
    db_file = tmp_dir / "test_opensolid.db"
    hdr = _headers(role="engineer")
    path = "/v1/artifacts/part_plate_01"
    orig = c.get(path, headers=hdr).json()["snapshot"]

    def model(h: float) -> dict:
        s = copy.deepcopy(orig)
        s["features"][0]["parameters"]["distance"] = h
        return s

    assert c.post(path + "/revisions", json={"snapshot": model(13)}, headers={**hdr, "If-Match": '"1"', "Idempotency-Key": "c-13"}).status_code == 201
    r_cfl = c.post(path + "/revisions", json={"snapshot": model(14)}, headers={**hdr, "If-Match": '"1"', "Idempotency-Key": "c-14"})
    assert r_cfl.status_code == 412
    cid = r_cfl.json()["diagnostics"]["conflictId"]

    r_copy = c.post(f"/v1/conflicts/{cid}/resolve", json={"action": "save_copy"}, headers=hdr)
    assert r_copy.status_code == 200, r_copy.text
    new_id = r_copy.json()["newArtifactId"]
    assert r_copy.json()["geometryHash"]
    assert abs(r_copy.json()["metrics"]["volumeMm3"] - 67200.0) < 0.1

    with sqlite3.connect(db_file) as conn:
        rec = conn.execute(
            "SELECT metrics, geometry_hash FROM revisions WHERE artifact_id=? AND rev=1",
            (new_id,),
        ).fetchone()
    assert rec is not None and rec[1] is not None and len(rec[1]) == 32
    assert abs(json.loads(rec[0])["volumeMm3"] - 67200.0) < 0.1


def test_r2_04_diagnose_0003_flags_repaired_custom_transform(tmp_path: Path) -> None:
    scripts_dir = str(Path(__file__).resolve().parents[2] / "scripts")
    if scripts_dir not in sys.path:
        sys.path.insert(0, scripts_dir)
    from diagnose_0003 import diagnose

    db_path = tmp_path / "diag.db"
    with sqlite3.connect(db_path) as conn:
        conn.execute("CREATE TABLE audit_logs (occurred_at TEXT, action TEXT, target_id TEXT, meta TEXT)")
        conn.execute("CREATE TABLE revisions (artifact_id TEXT, rev INT, status TEXT, snapshot TEXT, decision_signature TEXT)")
        conn.execute(
            "INSERT INTO audit_logs VALUES ('2026-12-24T00:00:00Z', 'migration.0003.demo_repair', 'asm_plates_01', '{}')"
        )
        custom_snap = {
            "occurrences": [
                {
                    "occurrenceId": "occ_4",
                    "partId": "part_plate_02",
                    "partRev": 2,
                    "transform": {"tx": 179, "ty": 70, "tz": 0, "rx": 0, "ry": 0, "rz": 0},
                }
            ]
        }
        conn.execute("INSERT INTO revisions VALUES ('asm_plates_01', 1, 'draft', ?, NULL)", (json.dumps(custom_snap),))

    report = diagnose(f"sqlite:///{db_path}")
    assert report["repairedBy0003"] is True
    assert report["status"] == "needs_manual_review"
    assert len(report["warnings"]) == 1
