# OpenSolid Exchange & API Contract (v1.1.0)

Conforms strictly to `PKG-02`, `API-02`, `API-03`, `REV-01`, `SYNC-11`, `SYNC-12`, and `SYNC-13`.

## Authentication Modes
- **Local mode (`OPENSOLID_LOCAL_MODE=true`)**: Single-user desktop/offline convenience mode.
- **Server mode (`OPENSOLID_LOCAL_MODE=false`, also when the variable is not set)**: Strict authentication. Forged client identity/role headers are **ignored**. Clients must call `POST /v1/auth/session` (or receive a signed token from the identity gateway) and pass a valid 5-part HMAC-SHA256 `X-Session-Token` (including expiry). Active DB `Membership` is required (`401 UNAUTHENTICATED` / `403 INVALID_SESSION` / `403 NO_MEMBERSHIP`).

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
| `X26` | OpenMath → OpenSolid | `ParameterSet` | Request | `0.12 m` → proposed `120 mm`; neither accept nor reject changes the part: `resultRef` has `applied: false`, `manualEntryRequired: true` |
| `X27` | OpenSolid → OpenMath | `BodyMetrics` | Release | Pins calc to source rev; `autoFeedbackLoop=true` rejected (`409 AUTO_LOOP_FORBIDDEN`) |
| `X32` | OpenSolid → OpenLaser | `FaceLoops` | Release | Requires planar face + fresh `confirmedContourHash` matching `rev.geometry_hash`; **both** propose and accept verify `units == "mm"`, `isPlanar`, `thicknessMm`, `outerLoop`, and `innerLoops` against `confirmed_contour_data` (`422 CONTOUR_PAYLOAD_MISMATCH` on tamper/mismatch) |
| `X33` | OpenSolid → OpenCad | `PartViews` | Binding | Lost/split face flags dependent dimensions `STALE_REF` |
| `X34` | OpenSolid → OpenERP | `AssemblyBOM` | Request | Grouped by `(article, materialCode, partRev)`; visibility-invariant; computed strictly from real DB revisions |

## Core Endpoints (v1.1.0 additions marked `*`)
- `POST /v1/auth/session` `*` — issues signed 5-part `X-Session-Token` (TTL 8h) for an authorized member.
- `GET /v1/projects`, `POST /v1/projects` `*`, `POST /v1/projects/{project_id}/artifacts` `*` — arbitrary project/part/assembly creation.
- `POST /v1/projects/{project_id}/export-package` (needs `export` and `read_draft`), `POST /v1/projects/import-package/validate`, `POST /v1/projects/import-package` — a package (`schemaVersion` 1.1; 1.0 is read too) opens as a new project with new ids in one transaction (`201`). A damaged, oversized or unknown package is `422` with a code, and nothing is written.
- **Request bodies** are strict JSON: `NaN`, `Infinity`, numbers out of range, NUL and broken Unicode, wrong types and missing fields answer `422`, mostly `INVALID_SCHEMA` with the name of the field.
- **Reading without `read_draft`** (`reader`, `auditor`): only published revisions, on every address. The latest published revision stays readable under a newer draft and is shown as the current one. `GET /v1/transfers` is empty, a package cannot be exported.
- A refusal for lack of rights (`403`) is kept in the audit log with `outcome: denied`.
- `POST /v1/parts/{id}/export/{fmt}` answers `409 RELEASE_BLOCKED` while an operation of the part is not built. `rebind` to a face that does not exist is `422 FACE_NOT_FOUND`; nothing is written.
- `POST /v1/transfers/{id}/accept` and `/reject`: the first decision stays; the opposite one is `409 INVALID_STATE`, the same one is a replay. A waiting proposal whose source object has a newer revision is listed with `isStale: true` and cannot be accepted (`412 STALE_TRANSFER_REVISION`).
- `GET /v1/parts/{artifact_id}/face-loops` `*` — extracts exact planar outer/inner loops, `thicknessMm`, and `units` from the real OCCT body.
- Face names (`<featureId>:face:<localKey>`) follow the whole history of the part and do not depend on caches or on intermediate results; they are the same as in v1.0 and v1.1. Builds `1.2.0-rc1`–`rc3` could give a face another name after a restart.
- `GET /v1/artifacts/{id}` checks that the confirmed face still exists and is the same one (stored loops, or the stored measurements for a v1.0 confirmation). If this cannot be proven, it answers `isStale: true` with `staleReason`; nothing is written. The project list shows the stored flag only.
- `POST /v1/parts/{artifact_id}/export/dxf`, `GET .../face-loops` — `face_ref` equal to the confirmed name means the confirmed face; without `face_ref` the confirmed face is used. If nothing is confirmed, `face-loops` shows the first horizontal face, and a DXF is refused with `422 FACE_NOT_SELECTED`. A confirmation that no longer matches gives `409 CONTOUR_UNCONFIRMED` until `confirm-contour` is repeated; an unknown, split or non-planar face gives `422 NON_PLANAR_FACE`. No file is stored in either case.
  - A DXF never shows a face the server picked (decision of 28.12.2026). A DXF answer tells the face in `X-Face-Ref` and `X-Face-Selection` (`explicit` or `confirmed`); the audit log keeps both. `face-loops` without `face_ref` takes the first horizontal face **by name**, which can be the floor of a pocket.
- A feature that cannot be read or built (a broken reference object, a number that is not a number, geometry that OpenCascade refuses) answers `422 INVALID_FEATURE` or `422 GEOMETRY_FAILED` with `diagnostics.featureId`, on preview, rebuild and revision creation. Nothing is written.
- `metrics.faces[].normal` of a planar face points out of the body. Face names are not derived from it: `base:face:top` of a revolve has always been its lower face. Tell faces apart by `normal` and `centroid`, not by the name.
- The web client highlights a face as a hint and never sends it: DXF and `confirm-contour` need a face picked on the shown geometry, a DXF also accepts a confirmed contour that is still current. `X-Face-Selection: explicit` only means that the request had a `face_ref`, not that a person chose it.
- `POST .../confirm-contour` — `faceRef` is the `topoRef` of a face; when it is absent or `null`, the face is confirmed only if exactly one planar face looks up, otherwise `422 FACE_NOT_SELECTED` and nothing is written. Anything else that does not name a face gives `422 INVALID_SCHEMA`. If the reference carries `evidence` and the part has changed so that the selected face is no longer certain, the answer is `409 CONTOUR_UNCONFIRMED`. `rebind` refuses an unreadable `newFaceRef` or `featureId` in the same way. Nothing is written in these cases.
- Bounds, `thicknessMm`, cut depths, STEP and DXF are computed from exact surfaces. They do not depend on the display mesh, on caches or on the order of requests. `thicknessMm` is the size of the body along the normal of the face.
- `POST /v1/parts/{artifact_id}/rebuild` — supports `preview: true` on any revision; `preview: false` and `rebind` on `in_review`/`approved`/`published`/`archived` return `409 REVISION_IMMUTABLE`.
- `POST /v1/assemblies/{artifact_id}/occurrences` `*`, `PATCH /v1/assemblies/{artifact_id}/occurrences/{occ_id}` `*` — add/update occurrences (immutable-revision guarded).
- `GET /v1/assemblies/{artifact_id}/bom`, `POST /v1/assemblies/{artifact_id}/solve`, `POST /v1/assemblies/{artifact_id}/section` — strictly load `(partId, partRev)` from DB (`404 PART_NOT_FOUND` / `PART_REVISION_NOT_FOUND` on missing refs; no fallback boxes or hardcoded volumes).
- **Faces in assembly mates.** `metrics.faces[].topoRef` from `GET /v1/artifacts/{part}`, `rebuild` and `rebind` carries `evidence`: part, revision, digest of the history, the feature that made the face, and the exact boundary. Put the complete `topoRef` into `refA`/`refB` and keep it unchanged; it is stored with the assembly snapshot. The field is optional and additive: earlier releases ignore it, no migration is needed.
  - `solve` proves both faces before solving. On the same history exactly one face must have the stored boundary. On another history the feature must keep its id, kind and profile, and exactly one of its faces must overlap the stored one, being equal, trimmed or grown; only the floor or top of a cut or extrusion may have moved along its direction. The name itself may change.
  - Otherwise the answer is `409 MATE_REF_UNCONFIRMED`; nothing is solved or written. `diagnostics.issues[]` has `mateId`, `side`, `occurrenceId`, `partId`, `partRev`, `faceRef`, `reason`, `detail` and `candidates` with complete references. Reasons: `SPLIT`, `DELETED`, `CHANGED`, `AMBIGUOUS`, `MISMATCH`, `MISSING`, `NO_EVIDENCE`, `INVALID`, `OTHER_PART`, `NO_DIRECTION`, `PART_BROKEN`, `PART_MISSING`, `UNPROVEN_SAVE`, `NORMAL_CHANGED`.
  - To repair: take a candidate or another face of that part revision, write its `topoRef` into the mate, save the assembly with `POST /v1/artifacts/{id}/revisions`, solve again.
  - A name without evidence is accepted only if this database shows which face it was. The part revision it was selected on is not recorded (older releases could move an occurrence to another `partRev` without a trace), so every revision of the part that existed when the assembly was saved has to lead to the same face, none of them edited in place since, and every release that could have written the name must have used it for that face. Only then saving the assembly adds evidence; otherwise the name stays bare and `solve` asks for a new choice.
  - Evidence of version 1 (build `2df61e5`) is accepted unless the assembly held a bare name before that does not confirm it (`UNPROVEN_SAVE`).
  - `offset_plane` and `limit_translation` are measured along the outward normal of `refA`. Releases up to `2df61e5` reported an inward normal for some faces of revolves; an old reference to such a face gives `NORMAL_CHANGED` for these two kinds until it is selected again.
  - `candidates` is never empty while the part has a body: if the face itself is not known, it lists faces that look the same way. They are a list to choose from, not a proof.
  - `GET /v1/artifacts/{assembly}` lists unproven references in `mateIssues`. `PATCH .../occurrences/{occ_id}` with another `partRev` is refused with the same `409` if a mate would lose its face.
  - Unusable occurrences or mates give `422 INVALID_MATE`. `point` with `axis` or `normal`, and `axis_x`/`axis_z` of a part, work as before. A cylindrical, conical or toroidal face gives its real axis.
- `POST /v1/artifacts/{id}/revisions` — accepts `If-Match` & `Idempotency-Key` (`201 Created` + `rev`, or `202 Accepted` + `operationId` with `Prefer: respond-async`).
- `POST /v1/artifacts/{id}/status` — lifecycle transition. Publishing an assembly requires every occurrence of its current revision, hidden ones included, to point to an existing part revision of the same organization; otherwise `409 ASSEMBLY_LINKS_BROKEN` with reasons in `diagnostics.issues`, and nothing is written. Drafts with broken links can still be stored and corrected. The transition, `POST /v1/parts/{id}/confirm-contour` and `POST /v1/artifacts/{id}/impact/decide` apply only to the state the request has read; if another request replaced it meanwhile, they return `409 CONCURRENT_WRITE` and write nothing.
- `POST /v1/artifacts/{id}/unpublish` — records the withdrawal reason and keeps the link, the status and the review signature. It applies only to the revision, content, status and earlier withdrawal reason the request has read; otherwise `409 CONCURRENT_WRITE` and nothing is written. Clients should also pass the revision they decided on, in `If-Match` or as `expectedRev` in the body (the header wins if both are sent). If it is not the current revision, the answer is `412 PRECONDITION_FAILED` with `expectedRev` and `currentRev` in `diagnostics`; a malformed or empty value gives `422 INVALID_IF_MATCH`. Neither writes anything or records a conflict. Access (`404`/`403`) is checked first. Without a condition, or with `If-Match: *`, the withdrawal applies to the current revision.
- `GET /v1/operations/{id}`, `POST /v1/operations/{id}/cancel` — operation tracking & cancellation.
- `POST /v1/transfers`, `POST /v1/transfers/{id}/accept`, `POST /v1/transfers/{id}/reject` — transactional transfer lifecycle.

## `SYNC-12` Verification Order
1. Authenticate & authorize caller role/scope (`401`/`403`) **first**.
2. Lookup `(org_id, scope, Idempotency-Key)` against canonical SHA-256 semantic fingerprint: exact match → replay; mismatch → `409 OP_MISMATCH`; legacy null fingerprint → `409 OP_UNVERIFIED`.
3. Only for **new** operations, verify `If-Match` base revision (`412 PRECONDITION_FAILED` records 3-way conflict; `unpublish` carries no edit, so it records none).

## Error Format (`API-03`)
All errors return `application/problem+json` containing `type`, `title`, `status`, `detail`, `code`, `traceId`, and `allowedAction`.
