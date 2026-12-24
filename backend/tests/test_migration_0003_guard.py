"""0003 repairs only an exact, never used v1.0 demo and leaves everything else alone (SLD-MIG-GUARD)."""

from __future__ import annotations

import importlib.util
import json
import shutil
import sqlite3
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
import sqlalchemy as sa
from test_diagnose_0003 import _add_revision, _edit, _snapshot, _sql, _v10_assembly, v10  # noqa: F401
from test_migrations import _alembic

ASM = "asm_plates_01"
PLATE = "part_plate_01"
REV_0002 = "0002_v1_1_contour_data"
REV_0003 = "0003_v1_2_schema_upgrade"

_PATH = Path(__file__).resolve().parents[1] / "alembic/versions/0003_v1_2_schema_and_demo_upgrade.py"
_spec = importlib.util.spec_from_file_location("migration_0003", _PATH)
assert _spec and _spec.loader
migration = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(migration)


@pytest.fixture()
def db(v10: Path, tmp_path: Path) -> Path:  # noqa: F811
    return Path(shutil.copy(v10, tmp_path / "t.db"))


def _verdict(db: Path) -> tuple[bool, str]:
    engine = sa.create_engine(f"sqlite:///{db}")
    try:
        with engine.connect() as conn:
            ok, _, reason = migration._is_unmodified_v10_demo(conn)
    finally:
        engine.dispose()
    return ok, reason


def _data(db: Path) -> dict[str, list[Any]]:
    """Every stored value except the columns that 0003 adds."""
    with sqlite3.connect(db) as c:
        c.row_factory = sqlite3.Row
        tables = ("artifacts", "revisions", "audit_logs", "comments", "conflicts", "transfers")
        added = {"snapshot_version"}
        return {
            t: [{k: r[k] for k in r.keys() if k not in added} for r in c.execute(f"SELECT * FROM {t} ORDER BY 1")]
            for t in tables
        }


def _links(db: Path) -> list[str]:
    return [f"{o['partId']}@{o['partRev']}" for o in _snapshot(db)["occurrences"]]


def _occ4(**change: Any) -> Callable[[dict[str, Any]], None]:
    return lambda s: s["occurrences"][3].update(change)


def _rename(s: dict[str, Any]) -> None:
    s["occurrences"][3]["name"] = "Крышка насоса"


def test_factory_demo_is_recognised(db: Path) -> None:
    assert _verdict(db) == (True, "exact_v10_draft_demo")


@pytest.mark.parametrize(
    ("change", "where"),
    [
        (_rename, "occurrences[3].name"),
        (_occ4(pinReason="Согласовано"), "occurrences[3].pinReason"),
        (lambda s: s["occurrences"][3].pop("pinReason"), "occurrences[3].pinReason"),
        (_occ4(visible=False), "occurrences[3].visible"),
        (_occ4(visible=1), "occurrences[3].visible"),
        (_occ4(grounded=True), "occurrences[3].grounded"),
        (_occ4(partRev=1), "occurrences[3].partRev"),
        (_occ4(partId="p_user"), "occurrences[3].partId"),
        (_occ4(materialCode="AL"), "occurrences[3].materialCode"),
        (_occ4(note="x"), "occurrences[3].note"),
        (lambda s: s["occurrences"][3]["transform"].update(tx=120.0000001), "occurrences[3].transform.tx"),
        (lambda s: s["occurrences"][0].update(name="Основание"), "occurrences[0].name"),
        (lambda s: s["occurrences"].reverse(), "occurrences[0]"),
        (lambda s: s["occurrences"].append(dict(s["occurrences"][0], occurrenceId="occ_5")), "occurrences"),
        (lambda s: s["occurrences"].pop(0), "occurrences"),
        (lambda s: s["mates"].append({"mateId": "m1"}), "mates"),
        (lambda s: s.update(section={"z": 5}), "section"),
    ],
)
def test_any_assembly_edit_blocks_the_repair(db: Path, change: Callable[[Any], Any], where: str) -> None:
    _edit(db, change)
    ok, reason = _verdict(db)
    assert not ok
    assert reason.startswith(f"modified:{ASM}@1.{where}")


@pytest.mark.parametrize(
    "change",
    [
        # The volume stays 48 000 mm^3 in both cases
        lambda s: s["features"][1]["parameters"]["profile"].update(x=40),
        lambda s: s["sketches"]["sk_base"]["points"]["p1"].update(fixed=True),
        lambda s: s["features"][0].update(name="Основание"),
    ],
)
def test_any_source_part_edit_blocks_the_repair(db: Path, change: Callable[[Any], Any]) -> None:
    _edit(db, change, PLATE)
    ok, reason = _verdict(db)
    assert not ok
    assert reason.startswith(f"modified:{PLATE}@1.")


@pytest.mark.parametrize("aid", [ASM, PLATE])
@pytest.mark.parametrize(
    ("sql", "expected"),
    [
        ("UPDATE artifacts SET title='Мой узел' WHERE artifact_id=?", "modified:"),
        ("UPDATE artifacts SET article='X-1' WHERE artifact_id=?", "modified:"),
        ("UPDATE artifacts SET status='approved' WHERE artifact_id=?", "modified:"),
        ("UPDATE artifacts SET is_stale=1 WHERE artifact_id=?", "modified:"),
        ("UPDATE artifacts SET confirmed_contour_hash='h' WHERE artifact_id=?", "modified:"),
        ("UPDATE revisions SET status='published' WHERE artifact_id=?", "protected_revision:"),
        ("UPDATE revisions SET decision_signature='sig' WHERE artifact_id=?", "protected_revision:"),
        ("UPDATE revisions SET reviewer_id='u' WHERE artifact_id=?", "protected_revision:"),
        ("UPDATE revisions SET release_blocked=1 WHERE artifact_id=?", "protected_revision:"),
        ("UPDATE revisions SET snapshot='{broken' WHERE artifact_id=?", "modified:"),
        ("UPDATE revisions SET metrics='{}' WHERE artifact_id=?", "modified:"),
        (
            "INSERT INTO comments (comment_id, org_id, artifact_id, rev, author_id, body)"
            " VALUES ('c', 'org_local', ?, 1, 'u', 'b')",
            "has_activity:comments",
        ),
        (
            "INSERT INTO audit_logs (org_id, actor_id, actor_role, action, target_type, target_id, trace_id, outcome,"
            " meta) VALUES ('org_local', 'u', 'admin', 'artifact.status.draft', 'artifact', ?, 't', 'ok', '{}')",
            "has_activity:audit_logs",
        ),
        (
            "INSERT INTO conflicts (conflict_id, org_id, artifact_id, base_rev, server_rev, base_snapshot,"
            " local_snapshot, server_snapshot, status) VALUES ('c', 'org_local', ?, 1, 1, '{}', '{}', '{}', 'open')",
            "has_activity:conflicts",
        ),
    ],
)
def test_metadata_decisions_and_activity_block_the_repair(db: Path, aid: str, sql: str, expected: str) -> None:
    _sql(db, sql, aid)
    ok, reason = _verdict(db)
    assert not ok
    assert reason.startswith(expected)


@pytest.mark.parametrize("aid", [ASM, PLATE])
def test_later_revision_blocks_the_repair(db: Path, aid: str) -> None:
    with sqlite3.connect(db) as c:
        _add_revision(c, aid, 2, _v10_assembly(), "2026-12-02 00:00:00")
    assert _verdict(db) == (False, f"has_user_revisions:{aid}")


@pytest.mark.parametrize("signed", [False, True])
def test_upgrade_keeps_renamed_and_signed_revision(db: Path, signed: bool) -> None:
    if signed:
        _sql(db, "UPDATE revisions SET status='published', decision_signature='s' WHERE artifact_id=?", ASM)
        _sql(db, "UPDATE artifacts SET status='published' WHERE artifact_id=?", ASM)
    else:
        _edit(db, _rename)
    before = _data(db)
    _alembic(db, "upgrade", "head")
    assert _data(db) == before
    _alembic(db, "upgrade", "head")
    assert _data(db) == before


def test_factory_demo_is_repaired_once_and_never_again(db: Path) -> None:
    before = _data(db)
    _alembic(db, "upgrade", "head")
    after = _data(db)
    assert _links(db) == [f"{PLATE}@1"] * 3 + ["part_plate_02@2"]
    expected = _v10_assembly()
    expected["occurrences"][3].update(partId="part_plate_02", partRev=2)
    assert _snapshot(db) == expected
    assert _snapshot(db, PLATE) == json.loads(before["revisions"][0]["snapshot"])
    _alembic(db, "upgrade", "head")
    assert _data(db) == after

    # The owner puts the old link back and removes the part. 0003 runs again after a downgrade
    _edit(db, _occ4(partId=PLATE, partRev=2))
    _sql(db, "DELETE FROM revisions WHERE artifact_id='part_plate_02'")
    _sql(db, "DELETE FROM artifacts WHERE artifact_id='part_plate_02'")
    chosen = _data(db)
    _alembic(db, "downgrade", REV_0002)
    _alembic(db, "upgrade", "head")
    assert _data(db) == chosen


def test_database_already_at_0003_is_not_touched(db: Path) -> None:
    """An RC2 copy with a wrong link: later upgrades neither repair nor revert it."""
    _alembic(db, "upgrade", REV_0003)
    _edit(db, _rename)
    before = _data(db)
    _alembic(db, "upgrade", "head")
    assert _data(db) == before
