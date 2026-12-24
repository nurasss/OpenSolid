"""Read-only pre-release check: does every assembly occurrence point to an existing part revision (SLD-LINK-CHECK).

Separate from diagnose_0003.py, which audits whether migration 0003 replaced a link. This script does not
care where a link came from, only whether its target exists in the organization that owns the assembly:
the same rule by which BOM and section answer 404. It never repairs, replaces or suggests a target.
Exit code: 0 = current revisions are fine (older ones may still be listed), 1 = a current revision has a
broken link, 2 = the check could not be done.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from typing import Any

from diagnose_0003 import _json, _open, _rows
from sqlalchemy import inspect, text
from sqlalchemy.engine import Connection, make_url

ACTIONS = [
    "Остановите выпуск и публикацию сборок из currentIssues. Базу вручную не правьте, миграции не откатывайте и не повторяйте.",
    "Снимите резервную копию и сохраните этот отчёт.",
    "Владелец сборки по чертежу или прежней документации решает, какая деталь и ревизия нужна. "
    "Скрипт замену не предлагает. Решение запишите.",
    "Если нужной ревизии нет, сначала создайте её в приложении в организации сборки.",
    "Запишите исправленный снимок новой ревизией сборки (POST /v1/artifacts/{id}/revisions с If-Match). "
    "Прежние ревизии, статусы и подписи не меняйте.",
    "Откройте спецификацию и сечение новой ревизии, затем повторите проверку. Выпуск возможен только при коде 0.",
]
REASONS = {
    # Codes of the API answers for the same link. A part of another organization is reported as absent, like in the API.
    "PART_NOT_FOUND": "такой детали нет в организации сборки",
    "PART_REVISION_NOT_FOUND": "такой ревизии детали нет",
    "LINK_INVALID": "в ссылке нет partId или целого partRev",
    "SNAPSHOT_UNREADABLE": "снимок или список вхождений не читается, ссылки проверить нельзя",
    "CURRENT_REVISION_MISSING": "текущей ревизии сборки нет в базе",
}


def _link_problem(occ: Any, org: str, parts: set[tuple[str, str]], revs: set[tuple[str, str, int]]) -> str | None:
    part, rev = (occ.get("partId"), occ.get("partRev")) if isinstance(occ, dict) else (None, None)
    try:
        number = int(rev)  # the API reads "2" as 2 too
        if not part or isinstance(rev, bool) or (isinstance(rev, float) and rev != number):
            return "LINK_INVALID"
    except (TypeError, ValueError, OverflowError):
        return "LINK_INVALID"
    if (org, str(part)) not in parts:
        return "PART_NOT_FOUND"
    return None if (org, str(part), number) in revs else "PART_REVISION_NOT_FOUND"


def _check_revision(
    row: dict[str, Any], parts: set[tuple[str, str]], revs: set[tuple[str, str, int]]
) -> list[dict[str, Any]]:
    snap = _json(row["snapshot"])
    occs = snap.get("occurrences", []) if isinstance(snap, dict) else None
    if not isinstance(occs, list):
        return [_issue(row, "SNAPSHOT_UNREADABLE")]
    return [_issue(row, code, occ) for occ in occs if (code := _link_problem(occ, row["org_id"], parts, revs))]


def _issue(row: dict[str, Any], code: str, occ: Any = None) -> dict[str, Any]:
    occ = occ if isinstance(occ, dict) else {}
    current = row["rev"] == row["current_rev"]
    link = f"{occ.get('partId')}@{occ.get('partRev')}" if occ else None
    where = f"{row['artifact_id']}@{row['rev']} ({'текущая' if current else 'не текущая'} ревизия, {row['status']})"
    target = f", вхождение {occ.get('occurrenceId')}, ссылка {link}" if occ else ""
    return {
        "orgId": row["org_id"],
        "assemblyId": row["artifact_id"],
        "assemblyRev": row["rev"],
        "current": current,
        "revisionStatus": row["status"],
        "signed": bool(row["decision_signature"]),
        "occurrenceId": occ.get("occurrenceId"),
        "link": link,
        "code": code,
        "message": f"{where}{target}: {REASONS[code]}.",
    }


def _collect(conn: Connection, org: str | None, report: dict[str, Any]) -> list[dict[str, Any]]:
    scope, params = (" AND a.org_id = :org", {"org": org}) if org else ("", {})
    # The artifact owns the tenant scope, as in the API
    known = _rows(
        conn,
        "SELECT a.org_id, a.artifact_id, r.rev FROM artifacts a"
        f" LEFT JOIN revisions r ON r.artifact_id = a.artifact_id WHERE 1 = 1{scope}",
        **params,
    )
    parts = {(k["org_id"], k["artifact_id"]) for k in known}
    revs = {(k["org_id"], k["artifact_id"], k["rev"]) for k in known}
    assemblies = _rows(
        conn,
        "SELECT org_id, artifact_id, current_rev, current_rev AS rev, status, NULL AS decision_signature"
        f" FROM artifacts a WHERE a.kind = 'assembly'{scope} ORDER BY org_id, artifact_id",
        **params,
    )
    issues = [
        _issue(a, "CURRENT_REVISION_MISSING")
        for a in assemblies
        if (a["org_id"], a["artifact_id"], a["current_rev"]) not in revs
    ]
    rows = conn.execute(
        text(
            "SELECT a.org_id, a.artifact_id, a.current_rev, r.rev, r.status, r.decision_signature, r.snapshot"
            " FROM artifacts a JOIN revisions r ON r.artifact_id = a.artifact_id"
            f" WHERE a.kind = 'assembly'{scope} ORDER BY a.org_id, a.artifact_id, r.rev"
        ),
        params,
    ).mappings()
    checked = 0
    for row in rows:
        checked += 1
        issues += _check_revision(dict(row), parts, revs)
    report["checked"] = {"assemblies": len(assemblies), "revisions": checked}
    return issues


def check_links(db_url: str, org: str | None = None) -> dict[str, Any]:
    report: dict[str, Any] = {
        "database": make_url(db_url).render_as_string(hide_password=True),
        "organization": org,
        "status": "ok",
        "checked": {"assemblies": 0, "revisions": 0},
        "currentIssues": [],
        "historicalIssues": [],
    }
    engine = _open(db_url)
    try:
        with engine.connect() as conn:
            # One snapshot for all queries
            if conn.dialect.name == "postgresql":
                conn.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY"))
            else:
                conn.exec_driver_sql("BEGIN")
            missing = {"organizations", "artifacts", "revisions"} - set(inspect(conn).get_table_names())
            if missing:
                raise LookupError(f"нет таблиц {', '.join(sorted(missing))}")
            if org and not _rows(conn, "SELECT 1 AS found FROM organizations WHERE org_id = :org", org=org):
                raise LookupError(f"организации {org} нет в базе")
            issues = _collect(conn, org, report)
    finally:
        engine.dispose()
    report["currentIssues"] = [i for i in issues if i["current"]]
    report["historicalIssues"] = [i for i in issues if not i["current"]]
    if report["currentIssues"]:
        report["status"] = "needs_manual_review"
        report["operatorActions"] = ACTIONS
    elif report["historicalIssues"]:
        report["status"] = "historical_only"
        report["note"] = "Текущие ревизии исправны. Прежние ревизии не переписывайте и не выпускайте."
    return report


def main() -> int:
    parser = argparse.ArgumentParser(description="Проверка ссылок сборок перед выпуском. Только чтение.")
    parser.add_argument("database_url", nargs="?", default=os.environ.get("DATABASE_URL", ""))
    parser.add_argument("--org", help="проверить и показать только одну организацию")
    args = parser.parse_args()
    if not args.database_url:
        parser.error("нужен DATABASE_URL")
    if args.org == "":  # an unset shell variable must not widen the report to every organization
        parser.error("пустое значение --org")
    try:
        report = check_links(args.database_url, args.org)
    except Exception as exc:  # any failure means "not checked", never "ok"
        print(f"Проверка не выполнена: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 2
    print(json.dumps(report, ensure_ascii=False, indent=2, default=str))
    return 1 if report["currentIssues"] else 0


if __name__ == "__main__":
    sys.exit(main())
