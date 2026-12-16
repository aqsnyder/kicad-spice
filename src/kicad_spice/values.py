"""Component values as KiCad schematics write them, turned into numbers.

KiCad and IEC 60062 put the multiplier where the decimal point goes (4u7, 1k5, 9M09, 0R1), and a
schematic may also say 2.8Meg, 470nF or 10 kOhm. SPICE reads "M" as milli, so the deck never gets the
text: it gets the number, written out in full.
"""
import re

_MULT = {"f": 1e-15, "p": 1e-12, "n": 1e-9, "u": 1e-6, "µ": 1e-6, "μ": 1e-6, "m": 1e-3,
         "": 1.0, "r": 1.0, "R": 1.0, "k": 1e3, "K": 1e3, "M": 1e6, "Meg": 1e6, "meg": 1e6, "MEG": 1e6,
         "G": 1e9, "T": 1e12}
_UNITS = r"(?:F|H|Ω|ohms?|Ohms?|OHMS?)?"
_EXP = re.compile(r"^\s*\d+(?:\.\d*)?[eE][-+]?\d+\s*$")     # 4.7e-09: a number from the sidecar, as text
_RX = re.compile(r"^\s*(\d*)(?:\.(\d*))?\s*(Meg|meg|MEG|[fpnuµμmrRkKMGT]?)\s*(\d*)\s*" + _UNITS + r"\s*$")


def parse(text):
    """'4u7' -> 4.7e-06, '2.8Meg' -> 2.8e6, '0R' -> 0.0. Returns None when the text is not a value
    (a part number, 'DNP', an empty field)."""
    if text is None:
        return None
    t = str(text).strip()
    if _EXP.match(t):
        return float(t)
    m = _RX.match(t) or (_RX.match(t.split()[0]) if t.split() else None)   # "470n 50V": the first word
    if not m:
        return None
    whole, frac, mult, tail = m.groups()
    if frac and tail:
        return None                     # "1.5k2" is not a value
    if not whole and not frac and not tail:
        return None
    digits = (whole or "0") + "." + ((frac or "") + (tail or "") or "0")
    try:
        return float(digits) * _MULT[mult]
    except (KeyError, ValueError):
        return None


def spice(x):
    """A number as the deck writes it: plain scientific notation, no SPICE multiplier letters."""
    return f"{x:.6g}"


def human(x, unit=""):
    """6800.0, 'Ω' -> '6.8 kΩ' (for reports)."""
    if x == 0:
        return f"0 {unit}".strip()
    for m, s in ((1e12, "T"), (1e9, "G"), (1e6, "M"), (1e3, "k"), (1, ""), (1e-3, "m"), (1e-6, "µ"),
                 (1e-9, "n"), (1e-12, "p"), (1e-15, "f")):
        if abs(x) >= m * 0.9995:
            return f"{x / m:.3g} {s}{unit}".strip()
    return f"{x:.3g} {unit}".strip()
