"""Fluids for a flow analysis: density, viscosity and speed of sound.

Air and water follow their temperature; the other gases follow it as ideal gases, and the other
liquids are given at one temperature. Any fluid can be described with its own density and viscosity
instead.

Sources: gas viscosities at 20 degrees C and ratios of specific heats from the CRC Handbook of Chemistry and
Physics; gas densities from the ideal gas law at 101325 Pa; air viscosity from Sutherland's formula
(mu0 = 1.716e-5 Pa s at 273.15 K, S = 110.4 K); water density from the McCutcheon formula and its
viscosity from the Vogel equation (both within 1 % of the IAPWS tables from 0 to 100 degrees C);
ISO VG oils have the kinematic viscosity of their grade at 40 degrees C (ISO 3448).
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Dict, List, Optional, Tuple

ATMOSPHERE_PA = 101325.0
GAS_CONSTANT = 8314.46  # J/(kmol K)
AIR_MOLAR_MASS = 28.9647
T0 = 273.15


class FluidError(ValueError):
    pass


@dataclass(frozen=True)
class Fluid:
    name: str
    density: float  # kg/m^3
    viscosity: float  # Pa s (dynamic)
    gas: bool
    sound_speed: Optional[float] = None  # m/s
    temperature: Optional[float] = None  # degrees C the values hold at
    note: str = ""

    @property
    def kinematic(self) -> float:
        """Kinematic viscosity in m^2/s."""
        return self.viscosity / self.density

    def describe(self) -> Dict[str, object]:
        out: Dict[str, object] = {"name": self.name, "density_kg_m3": _sig(self.density),
                                  "viscosity_pa_s": _sig(self.viscosity)}
        if self.temperature is not None:
            out["temperature_c"] = round(self.temperature, 1)
        if self.note:
            out["note"] = self.note
        return out


def _sig(x: float, digits: int = 4) -> float:
    if x == 0:
        return 0.0
    return round(x, digits - 1 - int(math.floor(math.log10(abs(x)))))


# gas: (molar mass kg/kmol, viscosity at 20 C in Pa s, ratio of specific heats)
GASES: Dict[str, Tuple[float, float, float]] = {
    "nitrogen": (28.0134, 1.76e-5, 1.40),
    "oxygen": (31.998, 2.04e-5, 1.40),
    "carbon dioxide": (44.01, 1.47e-5, 1.29),
    "helium": (4.0026, 1.96e-5, 1.667),
    "hydrogen": (2.016, 0.88e-5, 1.41),
    "argon": (39.948, 2.23e-5, 1.667),
    "methane": (16.043, 1.10e-5, 1.31),
}
# liquid: (density kg/m^3, viscosity Pa s, speed of sound m/s, temperature C)
LIQUIDS: Dict[str, Tuple[float, float, float, float]] = {
    "seawater": (1025.0, 1.08e-3, 1520.0, 20.0),
    "ethanol": (789.0, 1.20e-3, 1160.0, 20.0),
    "glycerol": (1261.0, 1.41, 1920.0, 20.0),
    "hydraulic oil iso vg 32": (870.0, 870.0 * 32e-6, 1400.0, 40.0),
    "hydraulic oil iso vg 46": (875.0, 875.0 * 46e-6, 1400.0, 40.0),
    "hydraulic oil iso vg 68": (880.0, 880.0 * 68e-6, 1400.0, 40.0),
}
ALIASES: Dict[str, str] = {
    "n2": "nitrogen", "o2": "oxygen", "co2": "carbon dioxide", "he": "helium", "h2": "hydrogen", "ar": "argon",
    "ch4": "methane", "natural gas": "methane", "sea water": "seawater", "salt water": "seawater",
    "alcohol": "ethanol", "glycerin": "glycerol", "glycerine": "glycerol",
    "oil": "hydraulic oil iso vg 46", "hydraulic oil": "hydraulic oil iso vg 46",
    "iso vg 32": "hydraulic oil iso vg 32", "iso vg 46": "hydraulic oil iso vg 46",
    "iso vg 68": "hydraulic oil iso vg 68", "vg32": "hydraulic oil iso vg 32", "vg46": "hydraulic oil iso vg 46",
    "vg68": "hydraulic oil iso vg 68", "fresh water": "water", "h2o": "water",
}


def names() -> List[str]:
    return ["air", "water"] + sorted(GASES) + sorted(LIQUIDS)


def air(temperature: float = 20.0, pressure: float = ATMOSPHERE_PA) -> Fluid:
    t = temperature + T0
    density = pressure * AIR_MOLAR_MASS / (GAS_CONSTANT * t)
    viscosity = 1.716e-5 * (t / T0) ** 1.5 * (T0 + 110.4) / (t + 110.4)
    return Fluid("air", density, viscosity, True, math.sqrt(1.4 * GAS_CONSTANT / AIR_MOLAR_MASS * t), temperature)


def water(temperature: float = 20.0) -> Fluid:
    if not 0.0 <= temperature <= 100.0:
        raise FluidError("water is liquid from 0 to 100 degrees C at atmospheric pressure, not at %g; give "
                         "density and viscosity for other conditions" % temperature)
    c = temperature
    density = 1000.0 * (1.0 - (c + 288.9414) / (508929.2 * (c + 68.12963)) * (c - 3.9863) ** 2)
    viscosity = 2.414e-5 * 10.0 ** (247.8 / (c + T0 - 140.0))
    return Fluid("water", density, viscosity, False, 1482.0, temperature)


def _gas(name: str, temperature: float) -> Fluid:
    molar, mu20, gamma = GASES[name]
    t = temperature + T0
    density = ATMOSPHERE_PA * molar / (GAS_CONSTANT * t)
    viscosity = mu20 * (t / 293.15) ** 0.7  # viscosity of gases rises with about T^0.7
    return Fluid(name, density, viscosity, True, math.sqrt(gamma * GAS_CONSTANT / molar * t), temperature)


def lookup(name: Optional[str] = None, temperature: Optional[float] = None, density: Optional[float] = None,
           viscosity: Optional[float] = None) -> Fluid:
    """The fluid called ``name`` ("air" when none is given) at ``temperature`` (degrees C, default 20).

    ``density`` (kg/m^3) and ``viscosity`` (Pa s) replace the table's values; given both, the name
    needs not be a known fluid."""
    key = " ".join((name or "air").strip().lower().replace("_", " ").replace("-", " ").split())
    key = ALIASES.get(key, key)
    if density is not None and density <= 0:
        raise FluidError("the density must be positive (kg/m^3)")
    if viscosity is not None and viscosity <= 0:
        raise FluidError("the viscosity must be positive (Pa s; water is 0.001)")
    if temperature is not None and not -200.0 <= temperature <= 2000.0:
        raise FluidError("the temperature is in degrees C; %g is out of range" % temperature)
    base: Optional[Fluid]
    if key == "air":
        base = air(20.0 if temperature is None else temperature)
    elif key == "water":
        base = water(20.0 if temperature is None else temperature)
    elif key in GASES:
        base = _gas(key, 20.0 if temperature is None else temperature)
    elif key in LIQUIDS:
        rho, mu, sound, at = LIQUIDS[key]
        note = ""
        if temperature is not None and abs(temperature - at) > 0.5 and viscosity is None:
            note = ("the table has %s at %g degrees C only; its viscosity changes much with temperature, so give "
                    "'viscosity' for %g degrees C" % (key, at, temperature))
        base = Fluid(key, rho, mu, False, sound, at, note)
    else:
        base = None
    if base is None:
        if density is None or viscosity is None:
            raise FluidError("unknown fluid %r. Known: %s. Any other fluid needs 'density' (kg/m^3) and "
                             "'viscosity' (Pa s)" % (name, ", ".join(names())))
        return Fluid(key, float(density), float(viscosity), float(density) < 50.0, None, temperature)
    if density is None and viscosity is None:
        return base
    return Fluid(base.name, float(density) if density is not None else base.density,
                 float(viscosity) if viscosity is not None else base.viscosity, base.gas, base.sound_speed,
                 base.temperature, "" if viscosity is not None else base.note)
