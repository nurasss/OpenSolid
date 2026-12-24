"""Canonical unit conversion and locale-aware numeric formatting for OpenSolid.

Canonical internal units:
- Length: millimeter (mm)
- Angle: radian (rad)
"""

from __future__ import annotations

import math
import re
from decimal import Decimal, InvalidOperation
from typing import Final

LINEAR_TO_MM: Final[dict[str, float]] = {
    "mm": 1.0,
    "cm": 10.0,
    "m": 1000.0,
    "in": 25.4,
    "inch": 25.4,
}

ANGLE_TO_RAD: Final[dict[str, float]] = {
    "rad": 1.0,
    "deg": math.pi / 180.0,
}

SUPPORTED_LOCALES: Final[frozenset[str]] = frozenset({"ru", "kk", "en"})
COMMA_DECIMAL_LOCALES: Final[frozenset[str]] = frozenset({"ru", "kk"})

# Material densities in kg/mm^3 (standard engineering alloys / plastics)
MATERIAL_DENSITY_KG_PER_MM3: Final[dict[str, float]] = {
    "STEEL_S235": 7.85e-6,
    "STEEL_AISI304": 7.93e-6,
    "AL_6061": 2.70e-6,
    "AL_5052": 2.68e-6,
    "BRASS_C360": 8.49e-6,
    "COPPER_C110": 8.96e-6,
    "TITANIUM_GR5": 4.43e-6,
    "ABS": 1.04e-6,
    "POM": 1.41e-6,
}

DEFAULT_MATERIAL_DENSITY_KG_PER_MM3: Final[float] = 7.85e-6


class UnitError(ValueError):
    """Raised when an unsupported or invalid unit is encountered."""


def to_mm(value: float, unit: str) -> float:
    """Convert a linear value from `unit` to canonical millimeters."""
    norm = unit.strip().lower()
    if norm not in LINEAR_TO_MM:
        raise UnitError(f"Unsupported linear unit '{unit}'. Allowed: {sorted(LINEAR_TO_MM)}")
    if not math.isfinite(value):
        raise UnitError(f"Non-finite numeric value: {value}")
    return value * LINEAR_TO_MM[norm]


def from_mm(value_mm: float, target_unit: str) -> float:
    """Convert a linear value from canonical millimeters to `target_unit`."""
    norm = target_unit.strip().lower()
    if norm not in LINEAR_TO_MM:
        raise UnitError(
            f"Unsupported linear unit '{target_unit}'. Allowed: {sorted(LINEAR_TO_MM)}"
        )
    if not math.isfinite(value_mm):
        raise UnitError(f"Non-finite numeric value: {value_mm}")
    return value_mm / LINEAR_TO_MM[norm]


def to_rad(value: float, unit: str) -> float:
    """Convert an angular value from `unit` to canonical radians."""
    norm = unit.strip().lower()
    if norm not in ANGLE_TO_RAD:
        raise UnitError(f"Unsupported angle unit '{unit}'. Allowed: {sorted(ANGLE_TO_RAD)}")
    if not math.isfinite(value):
        raise UnitError(f"Non-finite numeric value: {value}")
    return value * ANGLE_TO_RAD[norm]


def from_rad(value_rad: float, target_unit: str) -> float:
    """Convert an angular value from canonical radians to `target_unit`."""
    norm = target_unit.strip().lower()
    if norm not in ANGLE_TO_RAD:
        raise UnitError(
            f"Unsupported angle unit '{target_unit}'. Allowed: {sorted(ANGLE_TO_RAD)}"
        )
    if not math.isfinite(value_rad):
        raise UnitError(f"Non-finite numeric value: {value_rad}")
    return value_rad / ANGLE_TO_RAD[norm]


def parse_locale_number(raw: str | float | int) -> float:
    """Parse a number accepting decimal comma (`12,5`) or dot (`12.5`) and spaces."""
    if isinstance(raw, (int, float)):
        val = float(raw)
        if not math.isfinite(val):
            raise UnitError(f"Non-finite numeric value: {raw}")
        return val
    text = raw.strip().replace("\u00a0", "").replace("\u202f", "").replace(" ", "")
    if not text:
        raise UnitError("Empty numeric string")
    if "," in text and "." in text:
        # Decide decimal separator by rightmost occurrence
        if text.rfind(",") > text.rfind("."):
            text = text.replace(".", "").replace(",", ".")
        else:
            text = text.replace(",", "")
    elif "," in text:
        text = text.replace(",", ".")
    if not re.fullmatch(r"[+-]?(\d+(\.\d*)?|\.\d+)([eE][+-]?\d+)?", text):
        raise UnitError(f"Invalid numeric format: '{raw}'")
    try:
        dec = Decimal(text)
    except InvalidOperation as exc:
        raise UnitError(f"Invalid numeric format: '{raw}'") from exc
    val = float(dec)
    if not math.isfinite(val):
        raise UnitError(f"Non-finite numeric value: {raw}")
    return val


def format_locale_number(
    value: float,
    locale: str = "ru",
    decimals: int = 2,
    grouping: bool = True,
) -> str:
    """Format a float with locale decimal separator (`,` for ru/kk, `.` for en)."""
    loc = locale.split("-")[0].lower()
    if decimals < 0:
        raise ValueError("decimals must be >= 0")
    rounded = 0.0 if abs(value) < 10 ** (-(decimals + 3)) else value
    fmt = f"{rounded:,.{decimals}f}" if grouping else f"{rounded:.{decimals}f}"
    if loc in COMMA_DECIMAL_LOCALES:
        fmt = fmt.replace(",", "\u00a0").replace(".", ",")
    return fmt


def material_density(material_code: str) -> float:
    """Return material density in kg/mm^3."""
    return MATERIAL_DENSITY_KG_PER_MM3.get(
        material_code.strip().upper(),
        DEFAULT_MATERIAL_DENSITY_KG_PER_MM3,
    )
