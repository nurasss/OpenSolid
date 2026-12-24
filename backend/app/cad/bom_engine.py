"""Bill of Materials (BOM) grouping engine (SLD-F06, SLD-S02).

CRITICAL INVARIANT:
Grouping is performed strictly by (article, materialCode, partRev).
Hidden occurrences (visible=False) MUST ALWAYS remain included in the BOM.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from app.cad.assembly_solver import Occurrence
from app.core.units import material_density


@dataclass
class BomLine:
    article: str
    material_code: str
    part_rev: int
    part_id: str
    quantity: int
    unit_volume_mm3: float
    unit_mass_kg: float
    total_mass_kg: float
    occurrence_ids: list[str]
    hidden_count: int

    def to_dict(self) -> dict[str, Any]:
        return {
            "article": self.article,
            "materialCode": self.material_code,
            "partRev": self.part_rev,
            "partId": self.part_id,
            "quantity": self.quantity,
            "unitVolumeMm3": round(self.unit_volume_mm3, 3),
            "unitMassKg": round(self.unit_mass_kg, 6),
            "totalMassKg": round(self.total_mass_kg, 6),
            "occurrenceIds": self.occurrence_ids,
            "hiddenCount": self.hidden_count,
        }


def compute_bom(
    occurrences: list[Occurrence],
    part_volumes_mm3: dict[str, float],
) -> list[BomLine]:
    """Compute grouped BOM lines ignoring visibility state."""
    groups: dict[tuple[str, str, int], list[Occurrence]] = {}
    for occ in occurrences:
        key = (occ.article, occ.material_code.upper(), int(occ.part_rev))
        groups.setdefault(key, []).append(occ)

    lines: list[BomLine] = []
    for (article, material_code, part_rev), items in sorted(groups.items()):
        part_id = items[0].part_id
        rev_key = f"{part_id}@{part_rev}"
        vol = float(part_volumes_mm3.get(rev_key, part_volumes_mm3.get(part_id, 0.0)))
        unit_mass = vol * material_density(material_code)
        hidden_count = sum(1 for it in items if not it.visible)
        lines.append(
            BomLine(
                article=article,
                material_code=material_code,
                part_rev=part_rev,
                part_id=part_id,
                quantity=len(items),
                unit_volume_mm3=vol,
                unit_mass_kg=unit_mass,
                total_mass_kg=unit_mass * len(items),
                occurrence_ids=sorted(it.occurrence_id for it in items),
                hidden_count=hidden_count,
            )
        )
    return lines
