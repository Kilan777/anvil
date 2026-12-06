"""Isotropic material library for the structural / thermal solvers.

Fields (Anvil units): name, E (MPa), nu, density (kg/m^3), yield (MPa), k (W/m K), alpha (1/K, thermal
expansion, informational), color (hex hint for the UI), note.

Metals: typical handbook (MatWeb / ASM) values for the stated temper.
Plastics: values for *printed* parts, not injection-moulded datasheet values.  FDM numbers are for 100 %
infill, XY (in-layer) loading of a well-tuned print; across layers (Z) strength is typically 40-70 % of XY,
so treat the "yield" as an upper bound and use FOS >= 2-3 for FDM parts.  For brittle printed polymers
(PLA, CF-filled) "yield" is the tensile strength.  TPU is hyperelastic: linear results are only meaningful
for small strains (< ~5 %).  The carbon-fibre plate is modelled as quasi-isotropic in-plane; it is
much softer through the thickness, so out-of-plane / interlaminar results are not reliable.
"""
from __future__ import annotations

import copy

MATERIALS: dict[str, dict] = {}


def _add(name, E, nu, density, yld, k, alpha, color, note=""):
    MATERIALS[name] = {"name": name, "E": float(E), "nu": float(nu), "density": float(density),
                       "yield": float(yld), "k": float(k), "alpha": float(alpha), "color": color, "note": note}


# ---- metals
_add("Aluminum 6061-T6", 68900, 0.33, 2700, 276, 167, 23.6e-6, "#c3c9d0")
_add("Aluminum 7075-T6", 71700, 0.33, 2810, 503, 130, 23.4e-6, "#adb5be")
_add("Steel 1018", 205000, 0.29, 7870, 370, 51.9, 12.0e-6, "#8c9198", "cold drawn (hot rolled: yield ~220)")
_add("Steel 4140", 205000, 0.29, 7850, 655, 42.6, 12.3e-6, "#6f747b", "pre-hardened ~28-32 HRC (annealed: 415)")
_add("Stainless 304", 193000, 0.29, 8000, 215, 16.2, 17.3e-6, "#b9bec4", "annealed")
_add("Titanium Ti-6Al-4V", 113800, 0.342, 4430, 880, 6.7, 8.6e-6, "#9d9a8f", "annealed grade 5")
_add("Brass", 97000, 0.31, 8500, 310, 115, 20.5e-6, "#c9a442", "C360 half hard")
_add("Copper", 117000, 0.33, 8940, 250, 388, 17.0e-6, "#b87333", "C110 half hard (annealed: ~70)")

# ---- printed / engineering plastics (FDM unless noted; see module docstring)
_add("PLA", 3000, 0.35, 1240, 45, 0.13, 68e-6, "#f2f2ee", "FDM XY; brittle, creeps above ~45 C")
_add("PETG", 1700, 0.38, 1270, 45, 0.20, 60e-6, "#5fa8d3", "FDM XY")
_add("ABS", 1900, 0.35, 1040, 35, 0.17, 90e-6, "#3a3a3c", "FDM XY")
_add("ASA", 1900, 0.35, 1070, 37, 0.17, 95e-6, "#e9e6df", "FDM XY")
_add("Nylon PA12", 1700, 0.39, 1010, 45, 0.24, 110e-6, "#8a8a87", "MJF/SLS or FDM, conditioned")
_add("Nylon PA6-CF", 5000, 0.35, 1180, 80, 0.40, 40e-6, "#2b2b2d",
     "FDM XY; dry-as-printed ~6 GPa/100 MPa drops ~30 % when moisture-conditioned")
_add("TPU 95A", 26, 0.45, 1220, 8, 0.20, 150e-6, "#e05a47", "small-strain modulus; linear limit only")
_add("Polycarbonate", 2300, 0.37, 1200, 55, 0.20, 68e-6, "#dce6ec", "FDM XY")
_add("Delrin (POM)", 3100, 0.35, 1420, 70, 0.31, 110e-6, "#f4f3ee", "machined Delrin 150")
_add("Carbon fiber plate (quasi-iso)", 50000, 0.30, 1550, 400, 5.0, 2.0e-6, "#1c1c1e",
     "quasi-isotropic laminate, in-plane values")

DEFAULT_MATERIAL = "Aluminum 6061-T6"

_ALIASES = {"al 6061": "Aluminum 6061-T6", "6061": "Aluminum 6061-T6", "al 7075": "Aluminum 7075-T6",
            "7075": "Aluminum 7075-T6", "1018": "Steel 1018", "4140": "Steel 4140", "ss304": "Stainless 304",
            "304": "Stainless 304", "ti64": "Titanium Ti-6Al-4V", "ti-6al-4v": "Titanium Ti-6Al-4V",
            "pa12": "Nylon PA12", "pa6-cf": "Nylon PA6-CF", "pa-cf": "Nylon PA6-CF", "tpu": "TPU 95A",
            "pc": "Polycarbonate", "pom": "Delrin (POM)", "delrin": "Delrin (POM)",
            "carbon fiber": "Carbon fiber plate (quasi-iso)", "cf plate": "Carbon fiber plate (quasi-iso)"}


def get_material(name: str) -> dict:
    """Case-insensitive lookup (exact name, alias, or unique substring). Returns a copy."""
    key = name.strip().lower()
    for n, m in MATERIALS.items():
        if n.lower() == key:
            return copy.deepcopy(m)
    if key in _ALIASES:
        return copy.deepcopy(MATERIALS[_ALIASES[key]])
    hits = [n for n in MATERIALS if key in n.lower()]
    if len(hits) == 1:
        return copy.deepcopy(MATERIALS[hits[0]])
    raise KeyError(f"unknown material {name!r}" + (f" (ambiguous: {hits})" if hits else ""))


def material_names() -> list[str]:
    return list(MATERIALS)
