"""Exact mil <-> mm unit conversion helpers for JLCEDA Pro data coordinates."""

from __future__ import annotations

MIL_TO_MM: float = 0.0254
MM_TO_MIL: float = 1.0 / MIL_TO_MM


def mil_to_mm(value_mil: float, digits: int = 4) -> float:
    """Convert JLCEDA Pro data-origin mil value to millimeters."""
    return round(float(value_mil) * MIL_TO_MM, digits)


def mm_to_mil(value_mm: float, digits: int = 3) -> float:
    """Convert millimeters to JLCEDA Pro data-origin mil value."""
    return round(float(value_mm) * MM_TO_MIL, digits)


def point_mil_to_mm(x_mil: float, y_mil: float, digits: int = 4) -> tuple[float, float]:
    return (mil_to_mm(x_mil, digits), mil_to_mm(y_mil, digits))


def point_mm_to_mil(x_mm: float, y_mm: float, digits: int = 3) -> tuple[float, float]:
    return (mm_to_mil(x_mm, digits), mm_to_mil(y_mm, digits))
