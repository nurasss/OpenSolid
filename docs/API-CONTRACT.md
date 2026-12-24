# OpenSolid Exchange & API Contract (v1.0)

Conforms strictly to `PKG-02`, `API-02`, `API-03`, `SYNC-11`, `SYNC-12`, and `SYNC-13`.

## Canonical Envelope (`PKG-02`)
```json
{
  "schemaVersion": "1.0",
  "eventId": "evt-unique-id",
  "operationId": "op-unique-id",
  "projectId": "proj_opensolid_demo",
  "source": { "app": "OpenMath", "artifactId": "math_01", "rev": 1 },
  "target": "OpenSolid",
  "kind": "ParameterSet",
  "occurredAt": "2026-12-24T10:00:00Z",
  "payload": { "parameter": "length", "value": 0.12, "unit": "m" }
}
```
Route key: `(source.app, target, kind)`. Unknown profiles/routes are saved to `diagnostic_quarantine` and rejected with HTTP `422 UNKNOWN_PROFILE` without applying.

## Registered Wave 5 Routes
| Route | Direction | Kind | Semantics | Verification Guarantee |
| --- | --- | --- | --- | --- |
| `X26` | OpenMath → OpenSolid | `ParameterSet` | Request | `0.12 m` → proposed `120 mm`; reject leaves part unchanged |
| `X27` | OpenSolid → OpenMath | `BodyMetrics` | Release | Pins calc to source rev; `autoFeedbackLoop=true` rejected (`409 AUTO_LOOP_FORBIDDEN`) |
| `X32` | OpenSolid → OpenLaser | `FaceLoops` | Release | Requires planar face + fresh `confirmedContourHash`; 1 outer + N inner loops |
| `X33` | OpenSolid → OpenCad | `PartViews` | Binding | Lost/split face flags dependent dimensions `STALE_REF` |
| `X34` | OpenSolid → OpenERP | `AssemblyBOM` | Request | Grouped by `(article, materialCode, partRev)`; visibility-invariant |

## Core Commands (`API-02`)
- `POST /v1/artifacts/{id}/revisions` — accepts `If-Match` & `Idempotency-Key` (`201 Created` + `rev`, or `202 Accepted` + `operationId` with `Prefer: respond-async`).
- `GET /v1/operations/{id}` — resolves uncertain outcome; `POST /v1/operations/{id}/cancel` cancels safely.
- `POST /v1/transfers` — creates transfer proposal (`201`, or `200 replayed` on duplicate `eventId`).
- `POST /v1/transfers/{id}/accept` — commits choice & emits outbox event atomically.

## `SYNC-12` Verification Order
1. Authenticate & authorize caller role/scope (`403 FORBIDDEN`) **first**.
2. Lookup `(org_id, scope, Idempotency-Key)` against canonical SHA-256 semantic fingerprint: exact match → replay; mismatch → `409 OP_MISMATCH`; legacy null fingerprint → `409 OP_UNVERIFIED`.
3. Only for **new** operations, verify `If-Match` base revision (`412 PRECONDITION_FAILED` records 3-way conflict).

## Error Format (`API-03`)
All errors return `application/problem+json` containing `type`, `title`, `status`, `detail`, `code`, `traceId`, and `allowedAction`.
