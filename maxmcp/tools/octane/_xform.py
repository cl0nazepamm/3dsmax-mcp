"""Convert 3ds Max coordinates to Octane coordinates.

Adapted from PowerOCS (powerocs/xform.py, commit a712e81).

Max uses row vectors, Z up, and system units. A node transform is four rows:
the X, Y and Z axes, then the translation.

Octane uses column vectors, Y up, and metres. A transform is a 3x4 matrix
stored row-major (12 floats); the fourth column is the translation.

A Max point (x, y, z) is the Octane point (x, z, -y) * metres_per_unit.
"""

from __future__ import annotations

from typing import Sequence

METERS_PER_UNIT = {
    "inches": 0.0254,
    "feet": 0.3048,
    "miles": 1609.344,
    "millimeters": 0.001,
    "centimeters": 0.01,
    "meters": 1.0,
    "kilometers": 1000.0,
}

# Octane axis i takes Max axis _AXIS[i] with sign _SIGN[i].
_AXIS = (0, 2, 1)
_SIGN = (1.0, 1.0, -1.0)


def meters_per_unit(system_type: str, system_scale: float = 1.0) -> float:
    """Metres in one Max system unit, from units.SystemType and units.SystemScale."""
    key = str(system_type).lstrip("#").lower()
    if key not in METERS_PER_UNIT:
        raise ValueError(f"unknown 3ds Max system unit {system_type!r}")
    return METERS_PER_UNIT[key] * float(system_scale)


def point(p: Sequence[float], scale: float) -> tuple[float, float, float]:
    """A Max position as an Octane position in metres."""
    return (p[0] * scale, p[2] * scale, -p[1] * scale)


def direction(v: Sequence[float]) -> tuple[float, float, float]:
    """A Max direction as an Octane direction. Not scaled."""
    return (v[0], v[2], -v[1])


def matrix(tm: Sequence[float], scale: float) -> list[float]:
    """A Max transform as an Octane 3x4 matrix.

    tm is 12 floats: the X axis row, Y axis row, Z axis row and translation
    row of a Max Matrix3. Returns 12 floats, row-major.
    """
    out = [0.0] * 12
    for i in range(3):
        for j in range(3):
            # Max axis rows are the columns of the column-vector matrix.
            out[i * 4 + j] = _SIGN[i] * _SIGN[j] * tm[_AXIS[j] * 3 + _AXIS[i]]
        out[i * 4 + 3] = _SIGN[i] * tm[9 + _AXIS[i]] * scale
    return out
