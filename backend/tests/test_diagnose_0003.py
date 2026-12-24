"""diagnose_0003: every revision is compared with the factory demo, nothing is written (SLD-DIAG)."""

from __future__ import annotations

import copy
import hashlib
import json
import shutil
import sqlite3
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from test_migrations import _alembic

SCRIPTS = Path(__file__).resolve().parents[2] / "scripts"
sys.path.insert(0, str(SCRIPTS))

from diagnose_0003 import FACTORY_OCCURRENCES, diagnose  # noqa: E402

from app.services.seed_service import _default_base_sketch, make_s01_feature_dicts  # noqa: E402

ASM = "asm_plates_01"


def _v10_assembly() -> dict[str, Any]:
    occs = copy.deepcopy(list(FACTORY_OCCURRENCES.values()))
    occs[3].update(partId="part_plate_01", partRev=2)
    return {"occurrences": occs, "mates": []}


@pytest.fixture(scope="module")
def v10(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """Database with the v1.0 (5bde5d3) factory demo, before 0003."""
    db = tmp_path_factory.mktemp("v10") / "v10.db"
    _alembic(db, "upgrade", "0002_v1_1_contour_data")
    now = "2026-12-01 00:00:00.000000"
    features = [{**f, "resultBodyId": f"body_{f['featureId']}"} for f in make_s01_feature_dicts()]
    plate = {"features": features, "sketches": _default_base_sketch()}
    volumes = {"partVolumes": {"part_plate_01@1": 48000.0, "part_plate_01@2": 57600.0}}
    rows = (
        ("part_plate_01", "part", "Пластина с двумя вырезами", "PLT-100x50", plate, {"volumeMm3": 48000.0}),
        (ASM, "assembly", "Сборка 4 пластин (SLD-S02)", "ASM-PLT-04", _v10_assembly(), volumes),
    )
    with sqlite3.connect(db) as c:
        c.execute("INSERT INTO organizations (org_id, name, created_at) VALUES ('org_local', 'o', ?)", (now,))
        c.execute(
            "INSERT INTO projects (project_id, org_id, name, default_unit, schema_version, owner_id, description,"
            " created_at, updated_at) VALUES ('proj_opensolid_demo', 'org_local', 'd', 'mm', '1.0', 'u', '', ?, ?)",
            (now, now),
        )
        for aid, kind, title, article, snap, metrics in rows:
            c.execute(
                "INSERT INTO artifacts (artifact_id, org_id, project_id, kind, title, article, material_code,"
                " current_rev, status, is_stale, owner_app, created_at, updated_at)"
                " VALUES (?, 'org_local', 'proj_opensolid_demo', ?, ?, ?, 'STEEL_S235', 1, 'draft', 0,"
                " 'OpenSolid', ?, ?)",
                (aid, kind, title, article, now, now),
            )
            _add_revision(c, aid, 1, snap, now, metrics)
    return db


@pytest.fixture(scope="module")
def migrated(v10: Path) -> Path:
    """The same database after a correct 0003 repair of the untouched demo."""
    db = v10.with_name("migrated.db")
    shutil.copy(v10, db)
    _alembic(db, "upgrade", "head")
    return db


@pytest.fixture()
def db(migrated: Path, tmp_path: Path) -> Path:
    return Path(shutil.copy(migrated, tmp_path / "t.db"))


def _add_revision(
    c: sqlite3.Connection, aid: str, rev: int, snap: Any, created: str, metrics: Any = None, status: str = "draft"
) -> None:
    c.execute(
        "INSERT INTO revisions (org_id, artifact_id, rev, status, snapshot, metrics, author_id, release_blocked,"
        " created_at) VALUES ('org_local', ?, ?, ?, ?, ?, 'u', 0, ?)",
        (aid, rev, status, json.dumps(snap), json.dumps(metrics or {}), created),
    )


def _sql(db: Path, sql: str, *args: Any) -> list[Any]:
    with sqlite3.connect(db) as c:
        return c.execute(sql, args).fetchall()


def _snapshot(db: Path, aid: str = ASM) -> dict[str, Any]:
    return json.loads(_sql(db, "SELECT snapshot FROM revisions WHERE artifact_id=? AND rev=1", aid)[0][0])


def _edit(db: Path, change: Callable[[dict[str, Any]], Any], aid: str = ASM) -> None:
    """RC2 kept user edits and replaced only the link, so editing a repaired copy gives the same content."""
    snap = _snapshot(db, aid)
    change(snap)
    _sql(db, "UPDATE revisions SET snapshot=? WHERE artifact_id=? AND rev=1", json.dumps(snap), aid)


def _hide_occ4(s: dict[str, Any]) -> None:
    s["occurrences"][3]["visible"] = False


def _check(db: Path) -> dict[str, Any]:
    """Diagnose twice: same answer, same bytes, no files created next to the database."""
    before = hashlib.sha256(db.read_bytes()).digest(), sorted(db.parent.iterdir())
    first = diagnose(f"sqlite:///{db}")
    assert diagnose(f"sqlite:///{db}") == first
    assert (hashlib.sha256(db.read_bytes()).digest(), sorted(db.parent.iterdir())) == before
    return first


def test_unchanged_demo_is_ok(db: Path) -> None:
    r = _check(db)
    assert (r["status"], r["warnings"], r["repairedBy0003"]) == ("ok", [], True)
    assert r["revisions"][0]["links"]["occ_4"] == "part_plate_02@2"


def test_visibility_only_edit_is_reported(db: Path) -> None:
    _edit(db, _hide_occ4)
    r = _check(db)
    assert r["status"] == "needs_manual_review"
    assert len(r["warnings"]) == 1
    for part in (f"{ASM}@1", "occ_4.visible: false", "part_plate_01@2", "part_plate_02@2"):
        assert part in r["warnings"][0]
    assert r["operatorActions"]


@pytest.mark.parametrize(
    ("change", "expected"),
    [
        (lambda s: s["occurrences"][3]["transform"].update(tx=179), "occ_4.transform.tx: 179"),
        (lambda s: s["occurrences"][0].update(grounded=False), "occ_1.grounded"),
        (lambda s: s["occurrences"][1].update(materialCode="AL"), "occ_2.materialCode"),
        (lambda s: s["occurrences"][3].update(name="Моя"), "occ_4.name"),
        (lambda s: s["occurrences"][3].pop("pinReason"), "occ_4.pinReason"),
        (lambda s: s["occurrences"][3].update(partRev=1), "occ_4.partRev"),
        (lambda s: s["occurrences"].pop(), "occ_4: отсутствует"),
        (lambda s: s["occurrences"].append({**s["occurrences"][0], "occurrenceId": "occ_5"}), "occ_5: добавлен"),
        (lambda s: s["mates"].append({"id": "m1"}), "mates"),
        (lambda s: s.update(note="x"), "note"),
        (lambda s: s.update(occurrences=[1]), "повреждён"),
    ],
)
def test_any_significant_difference_is_reported(db: Path, change: Callable[[Any], Any], expected: str) -> None:
    _edit(db, change)
    r = _check(db)
    assert r["status"] == "needs_manual_review"
    assert expected in r["warnings"][0]


def test_changed_source_part_is_reported(db: Path) -> None:
    # The volume stays 48 000 mm^3, so RC1 and RC2 treated the part as untouched
    _edit(db, lambda s: s["features"][1]["parameters"]["profile"].update(x=40), "part_plate_01")
    r = _check(db)
    assert "part_plate_01@1.f_cut_1.parameters.profile.x: 40" in r["warnings"][0]


def test_suspicious_early_revision_with_normal_latest(db: Path) -> None:
    normal = _snapshot(db)
    _edit(db, _hide_occ4)
    with sqlite3.connect(db) as c:
        _add_revision(c, ASM, 2, normal, "2099-01-01 00:00:00")
    r = _check(db)
    assert r["status"] == "needs_manual_review"
    assert [x["suspicious"] for x in r["revisions"]] == [True, False]
    assert len(r["warnings"]) == 1
    assert f"{ASM}@1 (ранняя" in r["warnings"][0] and f"{ASM}@2" in r["warnings"][0]


def test_edited_later_revision_with_inherited_link(db: Path) -> None:
    edited = _snapshot(db)
    _hide_occ4(edited)
    with sqlite3.connect(db) as c:
        _add_revision(c, ASM, 2, edited, "2099-01-01 00:00:00")
    r = _check(db)
    assert [x["suspicious"] for x in r["revisions"]] == [False, True]
    assert "саму эту ревизию миграция не меняла" in r["warnings"][0].lower()


@pytest.mark.parametrize("published", [False, True])
def test_protected_or_edited_demo_is_left_alone_and_ok(v10: Path, tmp_path: Path, published: bool) -> None:
    db = Path(shutil.copy(v10, tmp_path / "t.db"))
    if published:
        _sql(db, "UPDATE revisions SET status='published', decision_signature='s' WHERE artifact_id=?", ASM)
        _sql(db, "UPDATE artifacts SET status='published' WHERE artifact_id=?", ASM)
    else:
        _edit(db, _hide_occ4)
    _alembic(db, "upgrade", "head")
    r = _check(db)
    assert (r["status"], r["repairedBy0003"]) == ("ok", False)
    assert r["revisions"][0]["links"]["occ_4"] == "part_plate_01@2"


def _publish(db: Path, reason: str, decided: str | None) -> None:
    _sql(db, "UPDATE revisions SET status='published', decision_signature='s' WHERE artifact_id=?", ASM)
    _sql(db, "UPDATE audit_logs SET meta=? WHERE action LIKE 'migration%'", json.dumps({"reason": reason}))
    if decided:
        _sql(
            db,
            "INSERT INTO audit_logs (occurred_at, org_id, actor_id, actor_role, action, target_type, target_id,"
            " new_rev, trace_id, outcome, meta) VALUES (?, 'org_local', 'u', 'admin', 'artifact.status.approved',"
            " 'artifact', ?, 1, 't', 'ok', '{}')",
            decided, ASM,
        )


@pytest.mark.parametrize(
    ("reason", "decided", "expected"),
    [
        ("exact_v10_demo", "2026-12-02 00:00:00", "решение принято до миграции"),
        ("exact_v10_demo", None, "нельзя установить, принято решение"),
        ("exact_v10_demo", "2099-01-01 00:00:00", None),
        ("exact_v10_draft_demo", None, None),
    ],
)
def test_published_revision_repaired_by_0003(db: Path, reason: str, decided: str | None, expected: str | None) -> None:
    _publish(db, reason, decided)
    r = _check(db)
    assert r["status"] == ("needs_manual_review" if expected else "ok")
    assert expected is None or expected in r["warnings"][0]


def test_rc1_repair_with_newer_revision_already_present(db: Path) -> None:
    _sql(db, "UPDATE audit_logs SET meta=? WHERE action LIKE 'migration%'", '{"reason": "exact_v10_demo"}')
    with sqlite3.connect(db) as c:
        _add_revision(c, ASM, 2, _v10_assembly(), "2026-12-02 00:00:00")
    r = _check(db)
    assert f"уже существовали {ASM}@2" in r["warnings"][0]


def test_missing_audit_is_not_guessed(db: Path) -> None:
    _sql(db, "DELETE FROM audit_logs")
    r = _check(db)
    assert (r["status"], r["linkOrigin"]) == ("needs_manual_review", "unknown")
    assert "происхождение связи" in r["warnings"][0].lower()


def test_fresh_seed_is_ok_even_when_edited(client_ctx: Any) -> None:
    _, tmp = client_ctx
    db = tmp / "copy.db"
    with sqlite3.connect(tmp / "test_opensolid.db") as src, sqlite3.connect(db) as dst:
        src.backup(dst)
    _edit(db, _hide_occ4)
    r = diagnose(f"sqlite:///{db}")
    assert (r["status"], r["linkOrigin"]) == ("ok", "seed")


def test_reads_changes_still_in_wal(db: Path) -> None:
    c = sqlite3.connect(db)
    try:
        c.execute("PRAGMA journal_mode=WAL")
        snap = _snapshot(db)
        _hide_occ4(snap)
        c.execute("UPDATE revisions SET snapshot=? WHERE artifact_id=?", (json.dumps(snap), ASM))
        c.commit()
        assert diagnose(f"sqlite:///{db}")["status"] == "needs_manual_review"
    finally:
        c.close()


def test_cli_exit_codes_and_no_file_created(db: Path, tmp_path: Path) -> None:
    def run(path: Path) -> int:
        return subprocess.run(
            [sys.executable, str(SCRIPTS / "diagnose_0003.py"), f"sqlite:///{path}"], capture_output=True, check=False
        ).returncode

    assert run(db) == 0
    _edit(db, _hide_occ4)
    assert run(db) == 1
    missing, empty = tmp_path / "missing.db", tmp_path / "empty.db"
    empty.touch()
    assert (run(missing), run(empty)) == (2, 2)
    assert not missing.exists()
