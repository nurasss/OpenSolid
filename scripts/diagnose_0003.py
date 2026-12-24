"""Read-only check of databases that already went through migration 0003 (R2-04).

Early builds of 0003 repointed occ_4 of asm_plates_01 rev 1 from part_plate_01@2 to
part_plate_02@2 without checking that the demo assembly was really untouched:
RC1 ignored signatures and later revisions, RC2 ignored visibility, transforms, names, mates.

The script compares every revision with the factory demo and reports what the database
proves and what it cannot prove. It never repairs anything.
Exit code: 0 = ok, 1 = manual review needed, 2 = the check could not be done.
"""

from __future__ import annotations

import json
import os
import sqlite3
import sys
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from sqlalchemy import create_engine, inspect, text
from sqlalchemy.engine import Connection, Engine, make_url
from sqlalchemy.pool import NullPool

ASM = "asm_plates_01"
OLD_LINK = "part_plate_01@2"
NEW_LINK = "part_plate_02@2"
REPAIR_ACTION = "migration.0003.demo_repair"
# audit meta.reason -> which build wrote it. Only the second one checked for drafts and a single revision.
REASON_RC1 = "exact_v10_demo"
REASON_DRAFT_CHECKED = "exact_v10_draft_demo"

ACTIONS = [
    "Остановите выпуск и публикацию этой сборки. Базу не правьте и миграцию повторно не запускайте.",
    "Найдите резервную копию, снятую до времени миграции (auditEntries.occurred_at). Работайте с её копией.",
    f"Сравните в ней {ASM} (ревизии из предупреждений) с текущей базой: связь occ_4 и перечисленные отличия. "
    f"Миграция 0003 меняла связь только с {OLD_LINK} на {NEW_LINK}.",
    f"Владелец сборки решает, верна ли деталь {NEW_LINK} (12 мм). Решение запишите вместе с номером ревизии.",
    "Если связь неверна, исправьте её новой ревизией в приложении. Прежние ревизии и подписи не переписывайте.",
    "Если резервной копии нет, исходная связь остаётся неподтверждённой: не публикуйте сборку без решения владельца.",
]


def _occ(n: int, tx: int, ty: int, name: str) -> dict[str, Any]:
    return {
        "occurrenceId": f"occ_{n}",
        "partId": "part_plate_01",
        "partRev": 1,
        "article": "PLT-100x50",
        "materialCode": "STEEL_S235",
        "visible": True,
        "grounded": n == 1,
        "transform": {"tx": tx, "ty": ty, "tz": 0, "rx": 0, "ry": 0, "rz": 0},
        "name": name,
    }


# v1.0 factory assembly as it looks after a correct 0003 repair
FACTORY_OCCURRENCES = {
    "occ_1": _occ(1, 0, 0, "Пластина #1 (rev 1)"),
    "occ_2": _occ(2, 120, 0, "Пластина #2 (rev 1)"),
    "occ_3": _occ(3, 0, 70, "Пластина #3 (rev 1)"),
    "occ_4": {
        **_occ(4, 120, 70, "Пластина #4 (rev 2, pinned)"),
        "partId": "part_plate_02",
        "partRev": 2,
        "pinReason": "Pilot height 12 mm check (SLD-S02 / S03)",
    },
}
# Names written by the v1.1+ seeder, which creates part_plate_02 itself and needs no repair
SEEDED_NAMES = {
    "Пластина #1 (rev 1, 10 мм)",
    "Пластина #2 (rev 1, 10 мм)",
    "Пластина #3 (rev 1, 10 мм)",
    "Пластина #4 (rev 2, 12 мм, pinned)",
}


def _rect(x: float, y: float, w: float, h: float) -> dict[str, Any]:
    return {"kind": "rect", "x": x, "y": y, "width": w, "height": h}


# part_plate_01@1: 0003 built part_plate_02 from this model, not from the user's one
FACTORY_PLATE_FEATURES = {
    "f_base": {"kind": "extrude", "parentIds": [], "parameters": {"profile": _rect(0, 0, 100, 50), "distance": 10}},
    "f_cut_1": {
        "kind": "cut", "parentIds": ["f_base"], "parameters": {"profile": _rect(20, 20, 10, 10), "throughAll": True},
    },
    "f_cut_2": {
        "kind": "cut", "parentIds": ["f_cut_1"], "parameters": {"profile": _rect(70, 20, 10, 10), "throughAll": True},
    },
}


def _open(db_url: str) -> Engine:
    """Open without write access; SQLite must not create a missing file or -wal/-shm next to it."""
    url = make_url(db_url)
    if url.get_backend_name() != "sqlite":
        return create_engine(url, poolclass=NullPool)
    if not url.database or not Path(url.database).is_file():
        raise FileNotFoundError(f"SQLite database not found: {url.database}")
    path = Path(url.database).resolve()
    pending = any(Path(f"{path}{s}").exists() for s in ("-wal", "-journal"))
    uri = f"{path.as_uri()}?mode=ro" + ("" if pending else "&immutable=1")
    return create_engine("sqlite://", creator=lambda: sqlite3.connect(uri, uri=True), poolclass=NullPool)


def _json(value: Any) -> Any:
    if isinstance(value, str):
        try:
            return json.loads(value)
        except ValueError:
            return None
    return value


def _time(value: Any) -> datetime | None:
    if isinstance(value, str):
        try:
            value = datetime.fromisoformat(value)
        except ValueError:
            return None
    if not isinstance(value, datetime):
        return None
    return value if value.tzinfo else value.replace(tzinfo=UTC)


def _show(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, default=str)


def _same(a: Any, b: Any) -> bool:
    if isinstance(a, bool) or isinstance(b, bool):
        return a is b
    if isinstance(a, (int, float)) and isinstance(b, (int, float)):
        return abs(a - b) <= 1e-6
    return bool(a == b)


def _diff(path: str, actual: Any, expected: Any) -> list[str]:
    if isinstance(actual, dict) and isinstance(expected, dict):
        out: list[str] = []
        for key in sorted(set(actual) | set(expected)):
            sub = f"{path}.{key}"
            if key not in actual:
                out.append(f"{sub}: нет поля (в эталоне {_show(expected[key])})")
            elif key not in expected:
                out.append(f"{sub}: лишнее поле {_show(actual[key])}")
            else:
                out += _diff(sub, actual[key], expected[key])
        return out
    return [] if _same(actual, expected) else [f"{path}: {_show(actual)} (в эталоне {_show(expected)})"]


def _by_id(items: Any, key: str) -> dict[str, Any] | None:
    """Index by id, or None when the list is malformed or ids repeat."""
    if not isinstance(items, list) or not all(isinstance(i, dict) and i.get(key) for i in items):
        return None
    out = {str(i[key]): i for i in items}
    return out if len(out) == len(items) else None


def _assembly_differences(snap: Any) -> list[str]:
    if not isinstance(snap, dict):
        return ["снимок не читается"]
    occs = _by_id(snap.get("occurrences"), "occurrenceId")
    if occs is None:
        return ["список occurrences повреждён или содержит повторы"]
    out: list[str] = []
    for oid in sorted(set(occs) | set(FACTORY_OCCURRENCES)):
        if oid not in occs:
            out.append(f"{oid}: отсутствует")
        elif oid not in FACTORY_OCCURRENCES:
            out.append(f"{oid}: добавлен, связь {_link(occs[oid])}")
        else:
            out += _diff(oid, occs[oid], FACTORY_OCCURRENCES[oid])
    if snap.get("mates", []) != []:
        out.append("mates: есть сопряжения (в эталоне нет)")
    out += [f"{k}: лишний раздел снимка" for k in sorted(set(snap) - {"occurrences", "mates"})]
    return out


def _plate_differences(snap: Any) -> list[str]:
    feats = _by_id(snap.get("features") if isinstance(snap, dict) else None, "featureId")
    if feats is None:
        return ["part_plate_01@1: модель не читается"]
    actual = {
        fid: {k: f.get(k) for k in ("kind", "parentIds", "parameters")} for fid, f in feats.items()
    }
    return _diff("part_plate_01@1", actual, FACTORY_PLATE_FEATURES)


def _link(occ: Any) -> str:
    return f"{occ.get('partId')}@{occ.get('partRev')}"


def _links(snap: Any) -> dict[str, str]:
    occs = snap.get("occurrences") if isinstance(snap, dict) else None
    if not isinstance(occs, list):
        return {}
    return {str(o.get("occurrenceId")): _link(o) for o in occs if isinstance(o, dict)}


def _rows(conn: Connection, sql: str, **params: Any) -> list[dict[str, Any]]:
    # SELECT * because older schemas lack some columns
    return [dict(r) for r in conn.execute(text(sql), params).mappings()]


def _signature_reason(rev: dict[str, Any], repair_time: datetime | None, audit: list[dict[str, Any]]) -> str | None:
    """RC1 also rewrote signed revisions. Tell whether the decision is proven to be newer than the repair."""
    if rev.get("status", "draft") == "draft" and not rev.get("decision_signature"):
        return None
    times = [
        _time(a.get("occurred_at"))
        for a in audit
        if str(a.get("action", "")).startswith("artifact.status.")
        and a.get("target_id") == ASM
        and a.get("new_rev") == rev["rev"]
        and a.get("action") != "artifact.status.draft"
    ]
    label = f"статус {rev.get('status')}, подпись {'есть' if rev.get('decision_signature') else 'нет'}"
    if repair_time and any(t and t < repair_time for t in times):
        return f"{label}: решение принято до миграции, связь изменена после него"
    if not repair_time or not times or None in times:
        return f"{label}: по аудиту нельзя установить, принято решение до миграции или после"
    return None


def _order_reason(revs: list[dict[str, Any]], repair_time: datetime | None) -> str | None:
    """RC1 also rewrote rev 1 when newer revisions already existed."""
    before, unknown = [], []
    for r in revs:
        if r["rev"] == 1:
            continue
        created = _time(r.get("created_at"))
        if created is None or repair_time is None:
            unknown.append(f"{ASM}@{r['rev']}")
        elif created < repair_time:
            before.append(f"{ASM}@{r['rev']}")
    if before:
        return f"миграция изменила rev 1, когда уже существовали {', '.join(before)}"
    if unknown:
        return f"нельзя установить, существовали ли до миграции {', '.join(unknown)}"
    return None


def diagnose(db_url: str) -> dict[str, Any]:
    report: dict[str, Any] = {
        "database": make_url(db_url).render_as_string(hide_password=True),
        "repairedBy0003": False,
        "linkOrigin": "not_applicable",
        "revisions": [],
        "warnings": [],
        "status": "ok",
    }
    engine = _open(db_url)
    try:
        with engine.connect() as conn:
            if conn.dialect.name == "postgresql":
                conn.execute(text("SET TRANSACTION READ ONLY"))
            missing = {"audit_logs", "revisions"} - set(inspect(conn).get_table_names())
            if missing:
                report["status"] = "cannot_determine"
                report["warnings"].append(f"Нет таблиц {', '.join(sorted(missing))}: проверка невозможна.")
                return report
            audit = _rows(
                conn, "SELECT * FROM audit_logs WHERE action = :r OR target_id = :a", r=REPAIR_ACTION, a=ASM
            )
            revs = _rows(conn, "SELECT * FROM revisions WHERE artifact_id = :a ORDER BY rev", a=ASM)
            parts = _rows(
                conn, "SELECT * FROM revisions WHERE artifact_id IN ('part_plate_01', 'part_plate_02')"
            )
    finally:
        engine.dispose()
    _analyse(report, audit, revs, {f"{p['artifact_id']}@{p['rev']}": _json(p["snapshot"]) for p in parts})
    if report["warnings"]:
        report["status"] = "needs_manual_review"
        report["operatorActions"] = ACTIONS
    return report


def _analyse(
    report: dict[str, Any], audit: list[dict[str, Any]], revs: list[dict[str, Any]], parts: dict[str, Any]
) -> None:
    repairs = [a for a in audit if a.get("action") == REPAIR_ACTION]
    for r in revs:
        r["snapshot"] = _json(r["snapshot"])
    linked = [r["rev"] for r in revs if NEW_LINK in _links(r["snapshot"]).values()]
    latest = revs[-1]["rev"] if revs else None

    if repairs:
        report["repairedBy0003"] = True
        report["linkOrigin"] = "migration_0003"
        report["auditEntries"] = [
            {k: a.get(k) for k in ("occurred_at", "target_id", "trace_id")} | {"meta": _json(a.get("meta"))}
            for a in repairs
        ]
    elif linked:
        report["linkOrigin"] = _origin_without_audit(revs)

    meta = _json(repairs[0].get("meta")) if repairs else None
    reason = meta.get("reason") if isinstance(meta, dict) else None
    repair_time = _time(repairs[0].get("occurred_at")) if repairs else None
    if repairs:
        report["migrationBuild"] = {
            REASON_RC1: "1.2.0-rc1",
            REASON_DRAFT_CHECKED: "1.2.0-rc2 или новее",
        }.get(reason, "не установлена")
        # "full_snapshot" = the whole demo was compared before the repair; older builds wrote no such mark
        report["migrationCheck"] = (meta.get("check") if isinstance(meta, dict) else None) or "не указана"

    if repairs and not any(r["rev"] == 1 for r in revs):
        report["warnings"].append(
            f"{ASM}@1: аудит миграции 0003 есть, а изменённой ею ревизии в базе нет. Проверить связь нельзя."
        )

    for r in revs:
        rev, snap = r["rev"], r["snapshot"]
        ref = f"{ASM}@{rev}"
        reasons: list[str] = []
        diffs: list[str] = []
        if repairs:
            diffs = _assembly_differences(snap)
            # 0003 rewrote rev 1 only; a later revision matters while it still carries the new link
            if diffs and (rev == 1 or rev in linked or not isinstance(snap, dict)):
                reasons.append("отличия от заводской сборки: " + "; ".join(diffs))
            if rev == 1:
                if "part_plate_01@1" in parts:
                    plate = _plate_differences(parts["part_plate_01@1"])
                    if plate:
                        diffs = diffs + plate
                        reasons.append("исходная деталь отличается от заводской: " + "; ".join(plate))
                if reason != REASON_DRAFT_CHECKED:
                    reasons += filter(None, (_signature_reason(r, repair_time, audit), _order_reason(revs, repair_time)))
        elif report["linkOrigin"] == "unknown" and rev in linked:
            reasons.append(
                f"происхождение связи {NEW_LINK} не установлено: записи аудита миграции 0003 нет, "
                "а признаков, что базу создала версия 1.1+, недостаточно"
            )
        if rev in linked and NEW_LINK not in parts:
            reasons.append(f"ревизии {NEW_LINK} нет в базе")

        report["revisions"].append({
            "ref": ref,
            "status": r.get("status"),
            "signed": bool(r.get("decision_signature")),
            "latest": rev == latest,
            "links": _links(snap),
            "differences": diffs,
            "suspicious": bool(reasons),
        })
        if not reasons:
            continue
        head = f"{ref} ({'последняя' if rev == latest else 'ранняя'} ревизия, {r.get('status')}), " \
               f"связь occ_4 = {_links(snap).get('occ_4', 'нет')}"
        if repairs and rev == 1:
            head += f", до миграции 0003 была {OLD_LINK}"
            others = [f"{ASM}@{n}" for n in linked if n != 1]
            if others:
                reasons.append(f"связь {NEW_LINK} есть и в {', '.join(others)}")
        elif repairs and rev in linked:
            reasons.append("саму эту ревизию миграция не меняла, связь появилась в ней позже, подтвердите её")
        if repairs and diffs:
            reasons.append("когда внесены отличия, до миграции или после, база не показывает")
        report["warnings"].append(f"{head}. " + ". ".join(s[0].upper() + s[1:] for s in reasons) + ".")


def _origin_without_audit(revs: list[dict[str, Any]]) -> str:
    """'seed' only on positive evidence; traces of a v1.0 database or no traces at all mean 'unknown'."""
    names: set[Any] = set()
    for r in revs:
        metrics = _json(r.get("metrics"))
        if isinstance(metrics, dict) and OLD_LINK in (metrics.get("partVolumes") or {}):
            return "unknown"
        occs = r["snapshot"].get("occurrences") if isinstance(r["snapshot"], dict) else None
        names |= {str(o.get("name")) for o in occs or [] if isinstance(o, dict)}
    if names & {str(o["name"]) for o in FACTORY_OCCURRENCES.values()}:
        return "unknown"
    return "seed" if names & SEEDED_NAMES else "unknown"


if __name__ == "__main__":
    url = sys.argv[1] if len(sys.argv) > 1 else os.environ.get("DATABASE_URL", "")
    if not url:
        print("Usage: python scripts/diagnose_0003.py <DATABASE_URL>", file=sys.stderr)
        sys.exit(2)
    try:
        out = diagnose(url)
    except Exception as exc:  # any failure means "not checked", never "ok"
        print(f"Проверка не выполнена: {type(exc).__name__}: {exc}", file=sys.stderr)
        sys.exit(2)
    print(json.dumps(out, ensure_ascii=False, indent=2, default=str))
    sys.exit({"ok": 0, "needs_manual_review": 1}.get(out["status"], 2))
