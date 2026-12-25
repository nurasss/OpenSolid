"""Which face of the current body is the one whose flat contour was confirmed (SLD-F08, X32).

The confirmation stores a face name. A name alone proves nothing: versions 1.2.0-rc gave names in another way, so an
old name may be absent now or belong to another face. The name is therefore checked against what was stored together
with it, and nothing is ever chosen by name, order, area or position alone.
"""

from __future__ import annotations

from typing import Any

from app.cad.exchange_io import NonPlanarFaceError, extract_face_loops
from app.cad.kernel import BodyResult, KernelError
from app.cad.topo_naming import TopoRef

TOL_MM = 0.01
RECONFIRM = "planar contour must be re-confirmed."


class ContourNotCurrentError(KernelError):
    """The confirmed face cannot be identified with certainty. The message is meant for the user."""


class InvalidFaceRefError(KernelError):
    """The request does not name a face at all."""


def face_ref_from_json(value: Any) -> TopoRef:
    """The face named by a JSON object of a request."""
    if not isinstance(value, dict) or not all(isinstance(value.get(k), str) and value[k] for k in ("featureId", "localKey")):
        raise InvalidFaceRefError("faceRef is an object with text in featureId and localKey.")
    entity = value.get("entityType", "face")
    if entity not in ("face", "edge"):
        raise InvalidFaceRefError("entityType of faceRef is 'face'.")
    ref = TopoRef(feature_id=value["featureId"], local_key=value["localKey"], entity_type=entity)
    try:
        ref.canonical.encode("utf-8")
    except UnicodeEncodeError as exc:
        raise InvalidFaceRefError("faceRef holds text that is not valid Unicode.") from exc
    if value.get("canonical", ref.canonical) != ref.canonical:
        raise InvalidFaceRefError("canonical of faceRef does not match featureId, entityType and localKey.")
    return ref


def parse_face_ref(canonical: str) -> TopoRef:
    parts = canonical.split(":", 2)
    if len(parts) != 3 or parts[1] != "face" or not parts[0] or not parts[2]:
        raise KernelError("A face reference looks like <featureId>:face:<localKey>.")
    return TopoRef(feature_id=parts[0], entity_type="face", local_key=parts[2])


def _near(a: Any, b: Any, tol: float = TOL_MM) -> bool:
    return len(a) == len(b) and all(abs(float(x) - float(y)) <= tol for x, y in zip(a, b, strict=True))


def _same_loop(a: list[dict[str, float]], b: list[dict[str, float]]) -> bool:
    """The same closed polyline: any starting point, any direction."""
    if len(a) != len(b):
        return False
    p, q = ([(pt["x"], pt["y"]) for pt in loop] for loop in (a, b))
    return any(
        all(_near(x, y) for x, y in zip(p, turned[k:] + turned[:k], strict=True))
        for turned in (q, q[::-1])
        for k in range(len(q))
        if _near(p[0], turned[k])
    )


def _same_contour(stored: dict[str, Any], now: dict[str, Any]) -> bool:
    """One plane, one thickness and the same boundary: on one body this is the same face."""
    inner = list(now["innerLoops"])
    for loop in stored["innerLoops"]:
        match = next((i for i, other in enumerate(inner) if _same_loop(loop, other)), None)
        if match is None:
            return False
        inner.pop(match)
    return (
        not inner
        and _same_loop(stored["outerLoop"], now["outerLoop"])
        and _near(stored["normal"], now["normal"], 1e-4)
        and _near(stored["centroid"], now["centroid"])
        and _near([stored["thicknessMm"], stored["faceAreaMm2"]], [now["thicknessMm"], now["faceAreaMm2"]])
    )


def _same_summary(stored: dict[str, Any], now: dict[str, Any]) -> bool:
    return (
        bool(stored.get("isPlanar")) == now["isPlanar"]
        and stored.get("loopCount") == now["loopCount"]
        and _near(stored.get("normal", ()), now["normal"], 1e-4)
        and _near(stored.get("centroid", ()), now["centroid"])
        and _near([stored.get("areaMm2", -1.0)], [now["areaMm2"]])
    )


def find_confirmed_face(
    body: BodyResult,
    face_ref: str,
    contour: dict[str, Any] | None,
    metrics: dict[str, Any] | None,
) -> TopoRef:
    """The confirmed face under its present name, or ContourNotCurrentError.

    `contour`: loops stored by the confirmation (since v1.1). `metrics`: the measurements stored with the same
    revision, the only evidence of a v1.0 confirmation.
    """
    ref = parse_face_ref(face_ref)
    found = body.registry.resolve(ref)
    if found.status in ("SPLIT", "DELETED"):
        raise ContourNotCurrentError(f"The confirmed face '{face_ref}' is {found.status} in this body; {RECONFIRM}")
    complete = contour is not None and {
        "outerLoop", "innerLoops", "normal", "centroid", "thicknessMm", "faceAreaMm2"
    } <= contour.keys()

    if found.ok:
        now = extract_face_loops(body, ref)  # NonPlanarFaceError: not a contour at all
        if complete:
            assert contour is not None
            same = _same_contour(contour, now)
        else:
            stored = [
                f for f in (metrics or {}).get("faces", [])
                if isinstance(f.get("topoRef"), dict) and f["topoRef"].get("canonical") == face_ref
            ]
            current = next(f.to_dict() for f in body.face_summaries if f.topo_ref == ref)
            same = len(stored) == 1 and _same_summary(stored[0], current)
        if not same:
            raise ContourNotCurrentError(
                f"The name '{face_ref}' cannot be proven to mean the face that was confirmed; {RECONFIRM}"
            )
        return ref

    if complete:
        assert contour is not None
        matches = []
        for face in body.face_summaries:
            if face.is_planar and _near(face.normal, contour["normal"], 1e-4) and _near(face.centroid, contour["centroid"]):
                try:
                    if _same_contour(contour, extract_face_loops(body, face.topo_ref)):
                        matches.append(face.topo_ref)
                except NonPlanarFaceError:
                    continue
        if len(matches) == 1:
            return matches[0]
    raise ContourNotCurrentError(f"The confirmed face '{face_ref}' does not exist in this body; {RECONFIRM}")
