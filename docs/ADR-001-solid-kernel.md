# ADR-001: Choice of Solid Modeling Kernel, Tolerances, and STEP Profile

- **Status**: Accepted (Production Baseline v1.0)
- **Date**: 2026-12-24
- **Context**: OpenSolid (NURAS LABS, Wave 5) requires exact B-Rep parametric solid modeling, deterministic boolean operations (extrude, cut, revolve, fillet, chamfer, face split), exact volume/area metrics, persistent topological naming with split/deletion detection (SLD-N01), clash detection distinguishing face touching from positive overlap, and STEP round-trip fidelity with volume deviation ≤ 0.01%.

## Decision

### 1. Solid Kernel: OpenCASCADE Technology (OCCT) 8.0 via `cadquery-ocp`
- **Selected**: OpenCASCADE Technology (`cadquery-ocp` 8.0.x binary wheel on Python 3.12).
- **Alternatives considered**:
  - *Mesh/CSG engines (trimesh/manifold3d)*: Fast for boolean meshes, but cannot guarantee exact NURBS/analytic face topology, lack native `BRepTools.OuterWire_s` + exact planar wire extraction for DXF, lack native STEP AP214/AP203 export/import, and cannot detect topological face splits via `Modified`/`IsDeleted` history.
  - *Custom kernel from scratch*: High defect risk and poor boolean stability on fillets, chamfers, and tangencies.
- **Rationale**: OCCT provides exact analytic B-Rep geometry, mature boolean operations (`BRepAlgoAPI_Cut`, `BRepAlgoAPI_Fuse`, `BRepAlgoAPI_Common`, `BRepAlgoAPI_Splitter`), operation history tracking (`IsDeleted`, `Modified`, `Generated`), industrial STEP AP214IS read/write, STL tessellation, and exact volume/surface-area integration (`BRepGProp`).

### 2. Model Tolerances & Canonical Units
- **Canonical internal linear unit**: Millimeter (`mm`). All external units (`cm`, `m`, `in`) convert to `mm` at system boundaries; angular units convert to `rad` internally (`deg` displayed).
- **OCCT internal kernel precision**: `1e-6 mm` (exact analytic geometry construction).
- **Default model tolerance (`linearToleranceMm`)**: `0.01 mm` (used for sketch solver convergence residual `< 1e-4 mm`, clash penetration threshold `> 0.01 mm`, and planar face classification).
- **STEP round-trip volume tolerance**: `≤ 0.01%` relative deviation (`|V_import - V_orig| / V_orig * 100 <= 0.01`).
- **Mesh deflection (viewport & fast section slicing)**: linear deflection `0.1 mm`, angular deflection `0.2 rad` (does NOT affect exact B-Rep volume/DXF/STEP calculations).

### 3. STEP Profile
- **Export schema**: `AP214IS` (`write.step.schema = AP214IS`).
- **Units**: `MM` (`write.step.unit = MM`, `xstep.cascade.unit = MM`).
- **Product/assembly mode**: `write.step.assembly = 2` (preserve solids and hierarchy cleanly).
- **Validation on round-trip import**: verify declared units, solid count, shell count, closedness (manifold edge valence ≥ 2 + `BRepCheck_Analyzer`), open edge count, and exact volume deviation. Open shells are explicitly flagged (`isClosed = false`) and never silently accepted as closed solids.

### 4. Topological Naming Policy (SLD-N01)
- Derived faces and edges carry persistent references `(featureId, localKey, entityType)`.
- When an operation splits a face (`len(op.Modified(oldFace)) > 1`), the original key is marked `SPLIT` with explicit candidate keys. **Nearest-centroid fallback is strictly forbidden.**
- Deleted faces are marked `DELETED`. Dependent features transition to `NEEDS_REBIND`, preserving the last valid body and blocking release until explicitly rebound and verified.

## Consequences
- Positive: Exact CAD-grade geometry, native STEP AP214IS compatibility, deterministic boolean history, zero drift from mesh approximations.
- Trade-off: OCCT is heavy (~300 MB wheel) and requires careful process/memory sandboxing (`SEC-03` parser subprocess limits) and caching of tessellated meshes for sub-2s 100-occurrence cross-section slicing.
