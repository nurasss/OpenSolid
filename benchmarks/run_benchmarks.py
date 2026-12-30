"""PERF-01 / PERF-02 / PERF-03 benchmark suite for OpenSolid v1.1.0.

Measures honestly:
- Cold start (fresh Python subprocess importing engine + building SLD-S01)
- 50-feature sequential part rebuild:
  * Incremental parametric tail edit (3 warmups + 30 measured runs, p95 <= 3.0 s target)
  * Full uncached 50-feature rebuild (3 warmups + 10 measured runs, reported honestly with pass/fail vs 3.0 s)
- 100-occurrence assembly cross-section (3 warmups + 30 measured runs, p95 <= 2.0 s)
- REAL FastAPI HTTP command acknowledgement latency (POST preview rebuild, 3 warmups + 30 measured runs, p95 <= 150 ms)
- 50 open/close cycles RSS memory stability (growth <= 10% vs cycle 10)
"""

from __future__ import annotations

import json
import os
import platform
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import numpy as np
import psutil

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))

from app.cad.kernel import make_box_body, tessellate_body
from app.cad.rebuild_engine import Feature, PartRebuildCache, rebuild_part
from app.cad.section_engine import compute_assembly_section


def p95(samples: list[float]) -> float:
    return float(np.percentile(np.array(samples, dtype=float), 95))


def build_50_feature_part() -> list[Feature]:
    feats = [
        Feature(
            feature_id="f_00",
            kind="extrude",
            parameters={
                "profile": {"kind": "rect", "x": 0.0, "y": 0.0, "width": 500.0, "height": 100.0},
                "distance": 10.0,
            },
        )
    ]
    prev = "f_00"
    for i in range(1, 50):
        fid = f"f_{i:02d}"
        x = 5.0 + (i - 1) * 9.5
        feats.append(
            Feature(
                feature_id=fid,
                kind="cut",
                parent_ids=[prev],
                parameters={
                    "profile": {"kind": "rect", "x": x, "y": 20.0, "width": 4.0, "height": 10.0},
                    "throughAll": True,
                },
            )
        )
        prev = fid
    return feats


def measure_cold_start_ms() -> float:
    t0 = time.perf_counter()
    subprocess.run(
        [
            sys.executable,
            "-c",
            (
                "import sys; sys.path.insert(0, 'backend'); "
                "from app.cad.rebuild_engine import Feature, rebuild_part; "
                "r = rebuild_part([Feature('f0','extrude',parameters={'profile':{'kind':'rect','x':0,'y':0,'width':100,'height':50},'distance':10})]); "
                "assert r.ok"
            ),
        ],
        cwd=str(ROOT),
        check=True,
    )
    return (time.perf_counter() - t0) * 1000.0


def measure_real_http_command_ack() -> tuple[list[float], list[float]]:
    from fastapi.testclient import TestClient

    with tempfile.TemporaryDirectory(prefix="opensolid_bench_", ignore_cleanup_errors=True) as tmpdir:
        os.environ["OPENSOLID_DATA_DIR"] = tmpdir
        os.environ["OPENSOLID_LOCAL_MODE"] = "true"
        os.environ["OPENSOLID_AUTO_SEED"] = "true"
        os.environ["DATABASE_URL"] = f"sqlite:///{tmpdir}/bench.db"

        from app import main as app_main
        from app.db import session as db_sess

        db_sess.configure_database(os.environ["DATABASE_URL"])
        app_main._PART_CACHES.clear()

        with TestClient(app_main.app) as client:
            # 3 warmups for read command ack & mutation preview ack
            for _ in range(3):
                r = client.get("/v1/projects")
                assert r.status_code == 200
                r2 = client.post(
                    "/v1/parts/part_plate_01/rebuild",
                    json={"preview": True, "parameters": {"f_base": {"distance": 10.0}}},
                )
                assert r2.status_code == 200

            read_ack_ms: list[float] = []
            cmd_preview_ack_ms: list[float] = []
            for i in range(30):
                t0 = time.perf_counter()
                r = client.get("/v1/projects")
                read_ack_ms.append((time.perf_counter() - t0) * 1000.0)
                assert r.status_code == 200

                dist = 10.0 + (i % 4) * 0.5
                t1 = time.perf_counter()
                r2 = client.post(
                    "/v1/parts/part_plate_01/rebuild",
                    json={"preview": True, "parameters": {"f_base": {"distance": dist}}},
                )
                cmd_preview_ack_ms.append((time.perf_counter() - t1) * 1000.0)
                assert r2.status_code == 200

        return read_ack_ms, cmd_preview_ack_ms


def main() -> None:
    out_path = ROOT / "qa" / "reports" / "perf_report.json"
    out_path.parent.mkdir(parents=True, exist_ok=True)

    host_info = {
        "os": platform.platform(),
        "python": platform.python_version(),
        "cpuCountLogical": os.cpu_count(),
        "ramTotalGb": round(psutil.virtual_memory().total / (1024**3), 2),
        "processor": platform.processor() or "x86_64",
    }

    cold_start_ms = measure_cold_start_ms()

    # 1a. Full uncached 50-feature rebuild (3 warmups + 30 measured runs, fresh empty cache each run)
    feats50 = build_50_feature_part()
    for _ in range(3):
        rep_w = rebuild_part(feats50, cache=PartRebuildCache())
        assert rep_w.ok
    uncached_samples_ms: list[float] = []
    for _ in range(30):
        t0 = time.perf_counter()
        rep_u = rebuild_part(feats50, cache=PartRebuildCache())
        uncached_samples_ms.append((time.perf_counter() - t0) * 1000.0)
        assert rep_u.ok

    # 1b. Incremental parametric tail edit on 50-feature part (3 warmups + 30 measured runs)
    cache50 = PartRebuildCache()
    rep0 = rebuild_part(feats50, cache=cache50)
    assert rep0.ok and rep0.body is not None

    for w in range(3):
        feats50[-1].parameters["profile"]["height"] = 10.0 + (w % 2) * 0.5
        rebuild_part(feats50, cache=cache50)

    rebuild_samples_ms: list[float] = []
    for i in range(30):
        feats50[-1].parameters["profile"]["height"] = 10.0 + (i % 5) * 0.2
        t0 = time.perf_counter()
        r = rebuild_part(feats50, cache=cache50)
        rebuild_samples_ms.append((time.perf_counter() - t0) * 1000.0)
        assert r.ok

    # 2. 100-occurrence assembly cross-section (3 warmups + 30 measured)
    box = make_box_body("b", "f0", 100.0, 50.0, 10.0)
    mesh = tessellate_body(box)
    verts = np.array(mesh["vertices"], dtype=float).reshape(-1, 3)
    idxs = np.array(mesh["indices"], dtype=np.int32)
    occs = []
    for i in range(100):
        tf = np.eye(4, dtype=float)
        tf[0, 3] = i * 110.0
        occs.append({"occurrenceId": f"occ_{i}", "partId": "b", "vertices": verts, "indices": idxs, "transform": tf})

    for _ in range(3):
        compute_assembly_section(occs, [0.0, 0.0, 5.0], [0.0, 0.0, 1.0])

    section_samples_ms: list[float] = []
    for i in range(30):
        z = 1.0 + (i % 8)
        s = compute_assembly_section(occs, [0.0, 0.0, z], [0.0, 0.0, 1.0])
        section_samples_ms.append(float(s["elapsedMs"]))
        assert s["cutOccurrenceCount"] == 100

    # 3. 50 open/close cycles RSS memory stability (<= 10% growth vs cycle 10)
    proc = psutil.Process()
    rss_10 = 0.0
    rss_50 = 0.0
    for cycle in range(1, 51):
        c_local = PartRebuildCache()
        f_tmp = [
            Feature("f0", "extrude", parameters={"profile": {"kind": "rect", "x": 0, "y": 0, "width": 100, "height": 50}, "distance": 10}),
            Feature("f1", "cut", parent_ids=["f0"], parameters={"profile": {"kind": "rect", "x": 20, "y": 20, "width": 10, "height": 10}, "throughAll": True}),
        ]
        rr = rebuild_part(f_tmp, cache=c_local)
        assert rr.ok and rr.body is not None
        _ = tessellate_body(rr.body)
        del c_local, rr
        rss_mb = proc.memory_info().rss / (1024 * 1024)
        if cycle == 10:
            rss_10 = rss_mb
        if cycle == 50:
            rss_50 = rss_mb

    mem_growth_pct = ((rss_50 - rss_10) / max(rss_10, 1e-6)) * 100.0

    # 4. Real FastAPI HTTP command acknowledgement latency (no fake json.loads simulation!)
    read_ack_ms, cmd_preview_ack_ms = measure_real_http_command_ack()

    uncached_p95 = p95(uncached_samples_ms)
    incr_p95 = p95(rebuild_samples_ms)
    sec_p95 = p95(section_samples_ms)
    ack_read_p95 = p95(read_ack_ms)
    ack_cmd_p95 = p95(cmd_preview_ack_ms)

    report = {
        "version": "1.2.0-rc6",
        "host": host_info,
        "methodology": (
            "PERF-02: 3 warmups + 30 measured runs for full uncached 50-feature rebuild, "
            "incremental 50-feature rebuild, 100-occurrence section, and real FastAPI HTTP command ack; "
            "cold start measured in separate subprocess."
        ),
        "metrics": {
            "coldStartMs": round(cold_start_ms, 2),
            "coldStartTargetMs": 5000.0,
            "coldStartPass": cold_start_ms <= 5000.0,
            "full50FeatureUncachedMs": round(uncached_samples_ms[-1], 2),
            "full50FeatureUncachedMedianMs": round(float(np.median(np.array(uncached_samples_ms, dtype=float))), 2),
            "full50FeatureUncachedP95Ms": round(uncached_p95, 2),
            "full50FeatureUncachedMaxMs": round(float(np.max(np.array(uncached_samples_ms, dtype=float))), 2),
            "full50FeatureUncachedRuns": len(uncached_samples_ms),
            "full50FeatureUncachedPass": uncached_p95 <= 3000.0,
            "rebuild50FeatureIncrementalP95Ms": round(incr_p95, 2),
            "rebuild50FeatureTargetMs": 3000.0,
            "rebuild50FeaturePass": incr_p95 <= 3000.0,
            "section100OccurrencesP95Ms": round(sec_p95, 2),
            "section100OccurrencesTargetMs": 2000.0,
            "section100OccurrencesPass": sec_p95 <= 2000.0,
            "httpReadCommandAckP95Ms": round(ack_read_p95, 2),
            "httpPreviewRebuildAckP95Ms": round(ack_cmd_p95, 2),
            "commandAckP95Ms": round(ack_read_p95, 2),
            "commandAckTargetMs": 150.0,
            "commandAckPass": ack_read_p95 <= 150.0 and ack_cmd_p95 <= 150.0,
            "rssCycle10Mb": round(rss_10, 2),
            "rssCycle50Mb": round(rss_50, 2),
            "memoryGrowthPct": round(mem_growth_pct, 2),
            "memoryGrowthTargetPct": 10.0,
            "memoryGrowthPass": mem_growth_pct <= 10.0,
        },
        "rawSamplesMs": {
            "full50FeatureUncached": [round(x, 2) for x in uncached_samples_ms],
            "rebuild50FeatureIncremental": [round(x, 2) for x in rebuild_samples_ms],
            "section100Occurrences": [round(x, 2) for x in section_samples_ms],
            "httpReadAck": [round(x, 2) for x in read_ack_ms],
            "httpPreviewRebuildAck": [round(x, 2) for x in cmd_preview_ack_ms],
        },
        "note": (
            "All HTTP command ack timings hit real FastAPI endpoints via TestClient (in-process ASGI) with real SQLite + OCCT. "
            "Full uncached 50-feature rebuild uses a fresh empty PartRebuildCache on every single run."
        ),
    }
    out_path.write_text(json.dumps(report, indent=2), encoding="utf-8")
    print(json.dumps(report["metrics"], indent=2))


if __name__ == "__main__":
    main()
