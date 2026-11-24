"""Physically based photometry, camera exposure (EV100) and real-world presets.

Reference sensor model (ISO 12232 saturation-based speed; Frostbite / Filament):

    EV100 = log2(N^2 / t) - log2(S / 100)
    H     = 1 / (1.2 * 2^EV100)
    pixel = L * H                                 (1.0 = sensor saturation)

Unity-albedo rule:

    EV100 = log2(E / (1.2 * pi))

exposes a Lambertian surface of albedo rho under illuminance E (lux) at pixel value rho
(18% grey -> 0.18, white -> 1.0).
"""

from __future__ import annotations

import math
from typing import Any

SATURATION_K = 1.2
LUMENS_PER_WATT_555NM = 683.0

UNIT_ALIASES: dict[str, str] = {
    "cd/m2": "nits",
    "cd/m²": "nits",
    "nit": "nits",
    "nits": "nits",
    "lm/m2/sr": "nits",
    "lumen": "lm",
    "lumens": "lm",
    "lm": "lm",
    "candela": "cd",
    "candelas": "cd",
    "cd": "cd",
    "lux": "lx",
    "lx": "lx",
    "watt": "W",
    "watts": "W",
    "w": "W",
    "w/m2/sr": "W/m2/sr",
    "multiplier": "renderer",
    "x": "renderer",
    "renderer": "renderer",
}

PHOTOMETRIC_UNITS = ("lm", "cd", "nits")

# Measured real-world camera EV100 presets (unity-albedo rule: log2(E / (1.2 * pi))).
EXPOSURE_PRESETS: dict[str, dict[str, Any]] = {
    "snow": {"ev": 16.0, "lux": 247000, "wb": 6500, "label": "Bright sun on snow / sand"},
    "sunny": {"ev": 14.7, "lux": 100000, "wb": 5600, "label": "Clear noon direct sunlight (Sunny 16)"},
    "daylight": {"ev": 14.7, "lux": 100000, "wb": 5600, "label": "Clear noon direct sunlight"},
    "noon": {"ev": 13.8, "lux": 54500, "wb": 5600, "label": "Clear sky noon (typical horizontal)"},
    "shade": {"ev": 11.4, "lux": 10000, "wb": 7000, "label": "Full daylight open shade"},
    "golden_hour": {"ev": 10.5, "lux": 5500, "wb": 4200, "label": "Low sun / golden hour"},
    "overcast": {"ev": 10.0, "lux": 3900, "wb": 6500, "label": "Overcast daylight"},
    "heavy_overcast": {"ev": 8.1, "lux": 1000, "wb": 6500, "label": "Dark overcast day"},
    "studio": {"ev": 7.0, "lux": 480, "wb": 5600, "label": "Product / portrait studio"},
    "office": {"ev": 6.7, "lux": 400, "wb": 4500, "label": "Bright office / commercial interior"},
    "interior_day": {"ev": 6.7, "lux": 400, "wb": 5600, "label": "Daylit interior"},
    "interior": {"ev": 4.5, "lux": 85, "wb": 3200, "label": "Evening residential interior"},
    "living_room": {"ev": 4.5, "lux": 85, "wb": 3000, "label": "Living room at night"},
    "restaurant": {"ev": 3.8, "lux": 52, "wb": 2800, "label": "Dim restaurant / warm interior"},
    "night": {"ev": 3.3, "lux": 36, "wb": 4000, "label": "Night street lighting"},
    "dusk": {"ev": 1.0, "lux": 7.5, "wb": 5500, "label": "Clear twilight / dusk"},
    "moonlight": {"ev": -5.2, "lux": 0.1, "wb": 4100, "label": "Full moon night"},
}

# Measured / published real-world artificial light source presets.
LIGHT_PRESETS: dict[str, dict[str, Any]] = {
    "candle": {"intensity": 13.0, "unit": "lm", "kelvin": 1850},
    "kerosene": {"intensity": 50.0, "unit": "lm", "kelvin": 1900},
    "incandescent": {"intensity": 300.0, "unit": "lm", "kelvin": 2700},
    "led_bulb": {"intensity": 400.0, "unit": "lm", "kelvin": 3000},
    "bright_led": {"intensity": 800.0, "unit": "lm", "kelvin": 3000},
    "halogen": {"intensity": 1500.0, "unit": "lm", "kelvin": 3000},
    "fluorescent": {"intensity": 2000.0, "unit": "lm", "kelvin": 4000},
    "studio_fill": {"intensity": 2500.0, "unit": "lm", "kelvin": 5600},
    "studio_key": {"intensity": 5000.0, "unit": "lm", "kelvin": 5600},
    "photo_flash": {"intensity": 20000.0, "unit": "lm", "kelvin": 5600},
    "cinema_led": {"intensity": 35000.0, "unit": "lm", "kelvin": 3000},
    "street_light": {"intensity": 60000.0, "unit": "lm", "kelvin": 4000},
    "cinema_tungsten": {"intensity": 70000.0, "unit": "lm", "kelvin": 3200},
    "cinema_hmi": {"intensity": 150000.0, "unit": "lm", "kelvin": 5600},
    "monitor": {"intensity": 120.0, "unit": "nits", "kelvin": 6500},
    "srgb_monitor": {"intensity": 80.0, "unit": "nits", "kelvin": 6500},
    "led_volume": {"intensity": 1000.0, "unit": "nits", "kelvin": 6500},
    "outdoor_display": {"intensity": 1500.0, "unit": "nits", "kelvin": 6500},
}


def normalize_unit(name: str) -> str:
    return UNIT_ALIASES.get(name, UNIT_ALIASES.get(name.lower(), name))


def emitter_area_m2(kind: str, dims_m: dict[str, float], double_sided: bool = False) -> float:
    """Emitting surface area in square meters (0 when the kind has no area)."""
    if kind == "rectangle":
        area = max(0.0, float(dims_m.get("width", 0.0))) * max(0.0, float(dims_m.get("height", 0.0)))
        return area * (2.0 if double_sided else 1.0)
    if kind == "disk":
        r = max(0.0, float(dims_m.get("radius", 0.0)))
        area = math.pi * r * r
        return area * (2.0 if double_sided else 1.0)
    if kind == "sphere":
        r = max(0.0, float(dims_m.get("radius", 0.0)))
        return 4.0 * math.pi * r * r
    if kind == "cylinder":
        r = max(0.0, float(dims_m.get("radius", 0.0)))
        length = max(0.0, float(dims_m.get("length", 0.0)))
        return 2.0 * math.pi * r * length
    return 0.0


def convert_photometric(
    value: float,
    source: str,
    target: str,
    kind: str,
    dims_m: dict[str, float],
    double_sided: bool = False,
) -> float | None:
    """Convert `value` among lm / cd / nits for an ideal emitter of `kind` and metric `dims_m`.

    - Flat emitters (rectangle, disk): Lambertian; one-sided has pi lm/cd, double-sided 2*pi lm/cd.
      Projected area for luminance L = cd / A_proj is w*h or pi*r^2 (so double-sided spreads the
      same lm across 2x area, halving luminance per face).
    - Sphere: isotropic; 4*pi lm/cd, projected area pi*r^2, so L = lm / (4 * pi^2 * r^2).
    - Cylinder: Lambertian tube; pi^2 lm/cd, projected area 2*r*length, so L = lm / (2 * pi^2 * r * L).
    - Point: isotropic; 4*pi lm/cd, no area (so nits returns None).
    - Emitter (a surface wearing an emissive material): Lambertian over its whole area, lm = pi * nits * area.
    """
    src = normalize_unit(source)
    dst = normalize_unit(target)
    if src == dst:
        return value
    if src not in PHOTOMETRIC_UNITS or dst not in PHOTOMETRIC_UNITS:
        return None
    if kind == "rectangle":
        proj_area = float(dims_m.get("width", 0.0)) * float(dims_m.get("height", 0.0))
        lm_per_cd = 2.0 * math.pi if double_sided else math.pi
    elif kind == "disk":
        r = float(dims_m.get("radius", 0.0))
        proj_area = math.pi * r * r
        lm_per_cd = 2.0 * math.pi if double_sided else math.pi
    elif kind == "sphere":
        r = float(dims_m.get("radius", 0.0))
        proj_area = math.pi * r * r
        lm_per_cd = 4.0 * math.pi
    elif kind == "cylinder":
        proj_area = 2.0 * float(dims_m.get("radius", 0.0)) * float(dims_m.get("length", 0.0))
        lm_per_cd = math.pi * math.pi
    elif kind == "point":
        proj_area = 0.0
        lm_per_cd = 4.0 * math.pi
    elif kind == "emitter":
        # A surface of any shape: pi lm per m2 per nit. It has no one direction to hold candelas.
        if "cd" in (src, dst):
            return None
        proj_area = float(dims_m.get("area", 0.0))
        lm_per_cd = math.pi
    else:
        return None

    if "nits" in (src, dst) and proj_area <= 0.0:
        return None

    if src == "lm":
        candela = value / lm_per_cd
    elif src == "nits":
        candela = value * proj_area
    else:
        candela = value

    if dst == "lm":
        return candela * lm_per_cd
    if dst == "nits":
        return candela / proj_area
    return candela


def ev100_from_camera(iso: float = 100.0, f_number: float = 16.0, shutter: float = 1.0 / 125.0) -> float:
    """EV100 from ISO speed, f-number N, and shutter duration t in seconds."""
    if iso <= 0.0 or f_number <= 0.0 or shutter <= 0.0:
        raise ValueError("iso, f_number and shutter must be positive.")
    return math.log2((f_number * f_number) / shutter) - math.log2(iso / 100.0)


def shutter_from_ev100(ev100: float, iso: float = 100.0, f_number: float = 8.0) -> float:
    """Shutter duration in seconds for a target EV100 at given ISO and f-number."""
    if iso <= 0.0 or f_number <= 0.0:
        raise ValueError("iso and f_number must be positive.")
    return (f_number * f_number) / ((2.0 ** ev100) * (iso / 100.0))


def exposure_factor(ev100: float) -> float:
    """Linear luminance-to-pixel factor H = 1 / (1.2 * 2^EV100)."""
    return 1.0 / (SATURATION_K * (2.0 ** ev100))


def ev100_for_illuminance(lux: float) -> float:
    """Unity-albedo EV100: exposes a diffuse albedo-rho surface under `lux` at pixel rho."""
    if lux <= 0.0:
        raise ValueError("lux must be positive.")
    return math.log2(lux / (SATURATION_K * math.pi))


def ev100_for_luminance(nits: float) -> float:
    """EV100 at which a surface of `nits` cd/m^2 reaches sensor saturation (pixel 1.0)."""
    if nits <= 0.0:
        raise ValueError("nits must be positive.")
    return math.log2(nits / SATURATION_K)


def kelvin_to_linear_rgb(kelvin: float) -> list[float]:
    """Blackbody colour in linear sRGB, normalized so its largest channel is 1.0."""
    t = max(1000.0, min(40000.0, float(kelvin))) / 100.0
    if t <= 66.0:
        r = 255.0
        g = 99.4708025861 * math.log(t) - 161.1195681661
        b = 0.0 if t <= 19.0 else 138.5177312231 * math.log(t - 10.0) - 305.0447927307
    else:
        r = 329.698727446 * ((t - 60.0) ** -0.1332047592)
        g = 288.1221695283 * ((t - 60.0) ** -0.0755148492)
        b = 255.0
    vals = [max(0.0, min(255.0, c)) / 255.0 for c in (r, g, b)]
    linear = [c ** 2.2 for c in vals]
    peak = max(linear) or 1.0
    return [c / peak for c in linear]


def illuminance_at_point(
    value: float,
    unit: str,
    kind: str,
    dims_m: dict[str, float],
    distance_m: float,
    cos_theta: float = 1.0,
    double_sided: bool = False,
) -> float | None:
    """Approximate direct illuminance (lux) at `distance_m` from a light along its axis."""
    if value <= 0.0 or distance_m <= 0.0 or cos_theta <= 0.0:
        return 0.0
    cd = convert_photometric(value, unit, "cd", kind, dims_m, double_sided=double_sided)
    if cd is None:
        return None
    # For large area emitters close to the surface, damp the point-source singularity with emitter radius.
    if kind == "rectangle":
        r_eff = math.sqrt(max(0.0, dims_m.get("width", 0.0) * dims_m.get("height", 0.0)) / math.pi)
    elif kind in ("disk", "sphere"):
        r_eff = max(0.0, float(dims_m.get("radius", 0.0)))
    elif kind == "cylinder":
        r_eff = math.sqrt(max(0.0, 2.0 * dims_m.get("radius", 0.0) * dims_m.get("length", 0.0)) / math.pi)
    else:
        r_eff = 0.0
    denom = distance_m * distance_m + r_eff * r_eff
    return (cd * cos_theta) / max(denom, 1e-6)


def suggest_ev100(
    *,
    sun: dict[str, Any] | None = None,
    lights: list[dict[str, Any]] | None = None,
    environment: dict[str, Any] | None = None,
    subject_m: list[float] | None = None,
    meters_per_unit: float = 0.01,
    distance_scale: float = 1.0,
) -> tuple[float, str]:
    """Choose a physically sensible EV100 from the scene lighting described in a setup call.

    Returns (ev100, reason) so callers and agents always know why that exposure was chosen.
    """
    if sun is not None and sun.get("enabled", True) is not False:
        elevation = sun.get("elevation")
        if not isinstance(elevation, (int, float)) or isinstance(elevation, bool):
            elevation = 45.0
        sun_mult = sun.get("intensity", 1.0)
        if isinstance(sun_mult, dict):
            sun_mult = next((float(v) for v in sun_mult.values() if isinstance(v, (int, float))), 1.0)
        elif not isinstance(sun_mult, (int, float)) or isinstance(sun_mult, bool):
            sun_mult = 1.0
        sin_el = max(0.03, math.sin(math.radians(max(1.0, min(90.0, float(elevation))))))
        # Direct sun ~100,000 lx * sin(el) + clear sky ambient ~10,000 lx * sqrt(sin(el)).
        lux = max(10.0, float(sun_mult) * (100000.0 * sin_el + 10000.0 * math.sqrt(sin_el)))
        ev = round(ev100_for_illuminance(lux), 2)
        return ev, f"auto EV100 {ev:g} for sun at {float(elevation):g} deg (~{lux:.0f} lx)"

    if lights:
        target = subject_m or [0.0, 0.0, 0.0]
        total_lux = 0.0
        counted = 0
        scale_m = distance_scale * meters_per_unit
        for spec in lights:
            if not isinstance(spec, dict) or spec.get("enabled") is False:
                continue
            kind = spec.get("kind", "")
            preset = LIGHT_PRESETS.get(str(spec.get("preset", "")).lower()) if spec.get("preset") else None
            val = spec.get("intensity")
            unit = spec.get("unit")
            if val is None and preset:
                val, unit = preset["intensity"], preset["unit"]
            if isinstance(val, dict):
                picked = next(((v, normalize_unit(k)) for k, v in val.items()
                               if normalize_unit(k) in PHOTOMETRIC_UNITS and isinstance(v, (int, float))), None)
                if picked:
                    val, unit = picked
                else:
                    val = None
            if val is None:
                val, unit = 1500.0, "lm"
            elif unit is None:
                unit = "lm"
            else:
                unit = normalize_unit(str(unit))
            if not isinstance(val, (int, float)) or isinstance(val, bool) or unit not in PHOTOMETRIC_UNITS:
                continue
            dims_m = {}
            for k in ("width", "height", "radius", "length"):
                if isinstance(spec.get(k), (int, float)):
                    dims_m[k] = float(spec[k]) * scale_m
            pos = spec.get("position")
            if isinstance(pos, (list, tuple)) and len(pos) == 3:
                pos_m = [float(c) * scale_m for c in pos]
                dist_m = math.sqrt(sum((pos_m[i] - target[i]) ** 2 for i in range(3)))
            else:
                dist_m = 2.0
            dist_m = max(0.5, dist_m)
            lx = illuminance_at_point(float(val), unit, kind, dims_m, dist_m,
                                      double_sided=bool(spec.get("double_sided", False)))
            if lx is not None and lx > 0.0:
                total_lux += lx
                counted += 1
        if counted > 0 and total_lux > 0.0:
            ev = round(max(0.0, min(16.0, ev100_for_illuminance(total_lux))), 2)
            return ev, f"auto EV100 {ev:g} for {counted} light(s) (~{total_lux:.0f} lx at subject)"

    if environment is not None:
        return 8.0, "auto EV100 8 for HDRI environment (adjust ev if the HDRI is uncalibrated)"

    return 6.0, "default EV100 6"
