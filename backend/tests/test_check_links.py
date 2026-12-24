"""check_links: broken assembly links are found before release, nothing is written (SLD-LINK-CHECK)."""

from __future__ import annotations

import copy
import hashlib
import json
import shutil
import sqlite3
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts"))

from check_links import check_links  # noqa: E402
from diagnose_0003 import diagnose  # noqa: E402
from test_diagnose_0003 import (  # noqa: E402
    ASM,
    SCRIPTS,
    _add_revision,
    _edit,
    _snapshot,
    _sql,
    _v10_assembly,
    v10,  # noqa: F401
)
from test_migrations import _alembic  # noqa: E402

NOW = "2026-12-25 00:00:00.000000"


@pytest.fixture(scope="module")
def kept(v10: Path) -> Path:  # noqa: F811
    """An edited v1.0 demo: 0003 leaves it alone, so occ_4 still points to the absent part_plate_01@2."""
    db = Path(shutil.copy(v10, v10.with_name("kept.db")))
    _edit(db, lambda s: s["occurrences"][3]["transform"].update(tx=179))
    _alembic(db, "upgrade", "head")
    return db


@pytest.fixture()
def db(kept: Path, tmp_path: Path) -> Path:
    return Path(shutil.copy(kept, tmp_path / "t.db"))


def _check(db: Path, org: str | None = None) -> dict[str, Any]:
    """Check twice: same answer, same bytes, no files created next to the database."""
    before = hashlib.sha256(db.read_bytes()).digest(), sorted(db.parent.iterdir())
    first = check_links(f"sqlite:///{db}", org)
    assert check_links(f"sqlite:///{db}", org) == first
    assert (hashlib.sha256(db.read_bytes()).digest(), sorted(db.parent.iterdir())) == before
    return first


def _new_revision(db: Path, snap: Any, rev: int = 2) -> None:
    with sqlite3.connect(db) as c:
        _add_revision(c, ASM, rev, snap, NOW)
        c.execute("UPDATE artifacts SET current_rev=? WHERE artifact_id=?", (rev, ASM))


def _fixed() -> dict[str, Any]:
    snap = _v10_assembly()
    snap["occurrences"][3]["partRev"] = 1
    return snap


def _add_org_b(db: Path, part: str = "secret_part") -> None:
    with sqlite3.connect(db) as c:
        c.execute("INSERT INTO organizations (org_id, name, created_at) VALUES ('org_b', 'b', ?)", (NOW,))
        c.execute(
            "INSERT INTO projects (project_id, org_id, name, default_unit, schema_version, owner_id, description,"
            " created_at, updated_at) VALUES ('proj_b', 'org_b', 'b', 'mm', '1.0', 'u', '', ?, ?)",
            (NOW, NOW),
        )
        for aid, kind in ((part, "part"), ("asm_b", "assembly")):
            c.execute(
                "INSERT INTO artifacts (artifact_id, org_id, project_id, kind, title, article, material_code,"
                " current_rev, status, is_stale, owner_app, snapshot_version, created_at, updated_at)"
                " VALUES (?, 'org_b', 'proj_b', ?, 't', 'a', 'm', 1, 'draft', 0, 'OpenSolid', 1, ?, ?)",
                (aid, kind, NOW, NOW),
            )
        _add_revision(c, part, 1, {}, NOW)
        _add_revision(c, "asm_b", 1, {"occurrences": [{"occurrenceId": "b1", "partId": part, "partRev": 7}]}, NOW)
        c.execute("UPDATE revisions SET org_id='org_b' WHERE artifact_id IN (?, 'asm_b')", (part,))


def test_kept_demo_link_is_reported_while_the_0003_audit_stays_ok(db: Path) -> None:
    assert diagnose(f"sqlite:///{db}")["status"] == "ok"
    r = _check(db)
    assert (r["status"], r["historicalIssues"]) == ("needs_manual_review", [])
    assert r["checked"] == {"assemblies": 1, "revisions": 1}
    assert len(r["currentIssues"]) == 1
    issue = r["currentIssues"][0]
    assert {k: issue[k] for k in ("orgId", "assemblyId", "assemblyRev", "occurrenceId", "link", "code")} == {
        "orgId": "org_local", "assemblyId": ASM, "assemblyRev": 1, "occurrenceId": "occ_4",
        "link": "part_plate_01@2", "code": "PART_REVISION_NOT_FOUND",
    }
    for part in (f"{ASM}@1", "occ_4", "part_plate_01@2"):
        assert part in issue["message"]
    assert r["operatorActions"]
    assert "part_plate_02" not in json.dumps(r)


def test_repaired_demo_has_no_broken_links(v10: Path, tmp_path: Path) -> None:  # noqa: F811
    db = Path(shutil.copy(v10, tmp_path / "t.db"))
    _alembic(db, "upgrade", "head")
    r = _check(db)
    assert (r["status"], r["currentIssues"], r["historicalIssues"]) == ("ok", [], [])
    d = diagnose(f"sqlite:///{db}")
    assert (d["status"], d["migrationCheck"]) == ("ok", "full_snapshot")
    _sql(db, "UPDATE audit_logs SET meta='{\"reason\": \"exact_v10_draft_demo\"}'")
    d = diagnose(f"sqlite:///{db}")
    assert (d["status"], d["migrationCheck"]) == ("ok", "не указана")


def test_old_revision_is_historical_after_a_correct_new_one(db: Path) -> None:
    _new_revision(db, _fixed())
    r = _check(db)
    assert (r["status"], r["currentIssues"]) == ("historical_only", [])
    assert [(i["assemblyRev"], i["current"]) for i in r["historicalIssues"]] == [(1, False)]
    assert "operatorActions" not in r


def test_new_revision_with_the_same_link_is_current(db: Path) -> None:
    _new_revision(db, _snapshot(db))
    r = _check(db)
    assert r["status"] == "needs_manual_review"
    assert [i["assemblyRev"] for i in r["currentIssues"]] == [2]
    assert [i["assemblyRev"] for i in r["historicalIssues"]] == [1]


def test_current_revision_is_the_one_the_api_serves_not_the_highest(db: Path) -> None:
    with sqlite3.connect(db) as c:
        _add_revision(c, ASM, 2, _fixed(), NOW)
    assert _check(db)["status"] == "needs_manual_review"


def test_foreign_part_looks_the_same_as_an_absent_one(db: Path) -> None:
    snap = _fixed()
    snap["occurrences"][3].update(partId="secret_part")
    _new_revision(db, snap)
    absent = _check(db)
    assert [i["code"] for i in absent["currentIssues"]] == ["PART_NOT_FOUND"]
    _add_org_b(db)
    assert _check(db, "org_local")["currentIssues"] == absent["currentIssues"]
    # Without a filter each organization gets its own issues, and the first one's are unchanged
    issues = _check(db)["currentIssues"]
    assert [i for i in issues if i["orgId"] == "org_local"] == absent["currentIssues"]
    assert [(i["assemblyId"], i["link"], i["code"]) for i in issues if i["orgId"] == "org_b"] == [
        ("asm_b", "secret_part@7", "PART_REVISION_NOT_FOUND")
    ]


def test_org_filter_shows_nothing_of_the_other_organization(db: Path) -> None:
    _add_org_b(db)
    text = json.dumps(_check(db, "org_b"))
    assert "asm_b" in text
    assert not any(s in text for s in ("org_local", ASM, "part_plate"))
    text = json.dumps(_check(db, "org_local"))
    assert not any(s in text for s in ("org_b", "asm_b", "secret_part"))


@pytest.mark.parametrize(
    ("change", "code"),
    [
        ({"partRev": None}, "LINK_INVALID"),
        ({"partRev": "x"}, "LINK_INVALID"),
        ({"partRev": 1.5}, "LINK_INVALID"),
        ({"partRev": True}, "LINK_INVALID"),
        ({"partId": None}, "LINK_INVALID"),
        ({"partRev": 0}, "PART_REVISION_NOT_FOUND"),
        ({"partRev": "1"}, None),
    ],
)
def test_link_forms(db: Path, change: dict[str, Any], code: str | None) -> None:
    snap = copy.deepcopy(_fixed())
    snap["occurrences"][3].update(change)
    _new_revision(db, snap)
    assert [i["code"] for i in _check(db)["currentIssues"]] == ([code] if code else [])


@pytest.mark.parametrize("snap", [None, [], {"occurrences": None}, {"occurrences": {"a": 1}}])
def test_unreadable_current_snapshot_is_not_ok(db: Path, snap: Any) -> None:
    _new_revision(db, snap)
    assert [i["code"] for i in _check(db)["currentIssues"]] == ["SNAPSHOT_UNREADABLE"]


def test_missing_current_revision_is_not_ok(db: Path) -> None:
    _sql(db, "UPDATE artifacts SET current_rev=5 WHERE artifact_id=?", ASM)
    r = _check(db)
    assert [(i["assemblyRev"], i["code"]) for i in r["currentIssues"]] == [(5, "CURRENT_REVISION_MISSING")]


def test_agrees_with_the_api(client_ctx: Any) -> None:
    """The documented path: BOM 404 and exit 1, then a new revision through the API, BOM 200 and exit 0."""
    client, tmp = client_ctx
    url = f"sqlite:///{tmp / 'test_opensolid.db'}"
    hdr = {"X-Org-Id": "org_alpha", "X-User-Id": "usr_admin", "X-User-Role": "admin"}
    good = client.get(f"/v1/artifacts/{ASM}", headers=hdr).json()["snapshot"]
    assert check_links(url)["status"] == "ok"
    broken = copy.deepcopy(good)
    broken["occurrences"][3].update(partId="part_plate_01", partRev=99)
    for rev, snap, bom, status in ((1, broken, 404, "needs_manual_review"), (2, good, 200, "historical_only")):
        r = client.post(
            f"/v1/artifacts/{ASM}/revisions", json={"snapshot": snap}, headers={**hdr, "If-Match": f'"{rev}"'}
        )
        assert r.status_code == 201, r.text
        answer = client.get(f"/v1/assemblies/{ASM}/bom", headers=hdr)
        report = check_links(url)
        assert (answer.status_code, report["status"]) == (bom, status)
        if bom == 404:
            assert answer.json()["code"] == report["currentIssues"][0]["code"]


def test_cli_exit_codes(db: Path, tmp_path: Path) -> None:
    def run(*args: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [sys.executable, str(SCRIPTS / "check_links.py"), *args], capture_output=True, text=True, check=False
        )

    url = f"sqlite:///{db}"
    assert run(url).returncode == 1
    _new_revision(db, _fixed())
    done = run(url, "--org", "org_local")
    assert (done.returncode, json.loads(done.stdout)["status"]) == (0, "historical_only")
    missing, empty, broken = tmp_path / "missing.db", tmp_path / "empty.db", tmp_path / "broken.db"
    empty.touch()
    broken.write_text("not a database, just some text")
    for args in ([url, "--org", "nope"], [url, "--org", ""], *([f"sqlite:///{p}"] for p in (missing, empty, broken))):
        done = run(*args)
        assert (done.returncode, done.stdout) == (2, ""), args
    assert not missing.exists()
