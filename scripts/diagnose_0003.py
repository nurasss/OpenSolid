"""Read-only diagnostic script for databases that already ran migration 0003 (R2-04).

Checks whether audit_logs contains 'migration.0003.demo_repair' and verifies
whether asm_plates_01 occurrences match the canonical v1.0 factory transforms.
Does NOT mutate the database.
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

from sqlalchemy import create_engine, text

CANONICAL_OCC_TRANSFORMS = {
    "occ_1": {"tx": 0, "ty": 0, "tz": 0, "rx": 0, "ry": 0, "rz": 0},
    "occ_2": {"tx": 120, "ty": 0, "tz": 0, "rx": 0, "ry": 0, "rz": 0},
    "occ_3": {"tx": 0, "ty": 70, "tz": 0, "rx": 0, "ry": 0, "rz": 0},
    "occ_4": {"tx": 120, "ty": 70, "tz": 0, "rx": 0, "ry": 0, "rz": 0},
}


def diagnose(db_url: str) -> dict:
    engine = create_engine(db_url)
    report: dict = {"database": db_url, "repairedBy0003": False, "warnings": [], "status": "ok"}
    with engine.connect() as conn:
        audit = conn.execute(
            text(
                "SELECT occurred_at, target_id, meta FROM audit_logs "
                "WHERE action = 'migration.0003.demo_repair'"
            )
        ).mappings().all()
        if audit:
            report["repairedBy0003"] = True
            report["auditEntries"] = [dict(r) for r in audit]

        rev = conn.execute(
            text(
                "SELECT rev, status, snapshot, decision_signature "
                "FROM revisions WHERE artifact_id = 'asm_plates_01' ORDER BY rev DESC LIMIT 1"
            )
        ).mappings().first()
        if rev is not None:
            snap = rev["snapshot"]
            if isinstance(snap, str):
                snap = json.loads(snap)
            for occ in (snap or {}).get("occurrences", []):
                oid = occ.get("occurrenceId")
                exp_t = CANONICAL_OCC_TRANSFORMS.get(oid)
                act_t = occ.get("transform", {})
                if exp_t is not None and any(abs(float(act_t.get(k, -1)) - float(v)) > 1e-6 for k, v in exp_t.items()):
                    if report["repairedBy0003"]:
                        report["warnings"].append(
                            f"asm_plates_01 {oid} has custom transform {act_t} AND audit shows migration.0003.demo_repair ran; verify link {occ.get('partId')}@{occ.get('partRev')} against backup."
                        )
                        report["status"] = "needs_manual_review"
    return report


if __name__ == "__main__":
    url = sys.argv[1] if len(sys.argv) > 1 else os.environ.get("DATABASE_URL", "")
    if not url:
        print("Usage: python scripts/diagnose_0003.py <DATABASE_URL>", file=sys.stderr)
        sys.exit(2)
    out = diagnose(url)
    print(json.dumps(out, ensure_ascii=False, indent=2, default=str))
    sys.exit(0 if out["status"] == "ok" else 1)
