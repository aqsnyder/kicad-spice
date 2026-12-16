"""Which SPICE model each part of the schematic becomes.

Resistors, capacitors and inductors with a value become R, C and L elements by themselves. Every other
part needs an entry, looked up by its manufacturer part number, then its library symbol, then its value,
in the sidecar's [models] table and in each model library folder's models.toml:

    [models."OPAX123"]
    kind  = "opamp"                   # built in: opamp, short, res, cap, ind, open, subckt
    units = [[3, 2, 8, 4, 1], [5, 6, 8, 4, 7]]   # pins in model order, one list per unit (opamp: +in -in v+ v- out)
    gbw   = 5.5e6

    [models."VENDOR-PART"]
    kind = "subckt"
    file = "vendor/part.lib"           # relative to the file that names it; or `spice = '''...'''` inline
    name = "PART"
    pins = [1, 2, 3, 4]
    # placeholder = "why"              # a model you wrote yourself in place of the maker's: the report flags it

The tool ships no vendor models: many vendors' licences forbid passing them on. Point it at the folder
where you keep them.
"""
import re
import tomllib
from dataclasses import dataclass, field
from pathlib import Path

from .values import parse, spice

BUILTIN = {
    # A single-pole op amp whose output bends smoothly (tanh) to stop `headroom` short of each rail. Good for gain, bandwidth and bias points;
    # not for slew, noise, input range or supply current. Replace with the vendor's model for those.
    "KS_OPAMP": """.subckt KS_OPAMP inp inn vp vn out params: gbw=1e6 aol_db=110 rout=50 vos=0 headroom=0.01
Ein a 0 inp inn {pow(10, aol_db/20)}
Vos a a1 {vos}
Rp a1 b 1k
Cp b 0 {pow(10, aol_db/20)/(2*3.141592653589793*1000*gbw)}
Bclamp c 0 V = (v(vp)+v(vn))/2 + ((v(vp)-v(vn))/2-{headroom})*tanh((v(b)-(v(vp)+v(vn))/2)/((v(vp)-v(vn))/2-{headroom}))
Ro c out {rout}
.ends KS_OPAMP
""",
}
# Constructs only PSpice-style models use; any of them means the model needs ngspice's compatibility mode
_PSPICE = re.compile(r"(?im)\bPARAMS:|\bVALUE\s*=\s*\{|\bT_ABS\s*=|\bLIMIT\s*\(|^\s*\.FUNC\b")


def pspice_fixes(text):
    """What ngspice's PSpice mode still reads differently, mended. Returns (text, notes).

    Noiseless resistors: vendor macro-models (TI's among them) give their internal resistors a model with
    T_ABS=-273.15 so they add no thermal noise. ngspice ignores T_ABS on a resistor, so their noise
    swamps the model's own noise sources (a thousand times too much in one op-amp model). Each resistor
    that uses such a model gets ngspice's `noisy=0` instead."""
    notes = []
    quiet = {m.lower() for m in re.findall(r"(?im)^\s*\.model\s+(\S+)\s+RES\b[^\n]*T_ABS\s*=\s*-273", text)}
    if quiet:
        pat = re.compile(r"(?im)^(\s*R\S*\s+\S+\s+\S+\s+(" + "|".join(map(re.escape, quiet)) + r")\s+\S+[^\n]*?)\s*$")
        text, n = pat.subn(lambda mm: mm.group(1) if "noisy" in mm.group(1).lower() else mm.group(1) + " noisy=0", text)
        if n:
            notes.append(f"{n} resistors on a T_ABS=-273.15 (noiseless) model made noiseless with noisy=0")
    return text, notes


KINDS = ("opamp", "short", "res", "cap", "ind", "open", "subckt")


@dataclass
class Model:
    key: str
    kind: str
    units: list                       # [[pin, ...], ...]
    params: dict = field(default_factory=dict)
    name: str = ""                    # subckt name
    text: str = ""                    # subckt definition, for the deck
    origin: str = ""                  # where the entry came from
    source: str = ""                  # the model file as the entry names it, or "inline"
    dialect: str = "spice"            # "pspice": the run needs ngspice's PSpice compatibility mode
    notes: list = field(default_factory=list)
    placeholder: str = ""             # why the model is a stand-in, when it is one (the report flags it)


class ModelError(ValueError):
    pass


def _entry(key, spec, origin, base):
    kind = spec.get("kind", "subckt")
    if kind not in KINDS:
        raise ModelError(f"model {key!r} in {origin}: kind {kind!r} is not one of {', '.join(KINDS)}")
    units = spec.get("units") or ([spec["pins"]] if "pins" in spec else None)
    if units is None:
        units = [[1, 2]] if kind in ("short", "res", "cap", "ind") else None
    if units is None and kind != "open":
        raise ModelError(f"model {key!r} in {origin}: give `pins` (or `units`, one pin list per unit)")
    units = [[str(p) for p in u] for u in (units or [])]
    params = {k: v for k, v in spec.items()
              if k not in ("kind", "units", "pins", "file", "name", "spice", "dialect", "placeholder")}
    m = Model(key=key, kind=kind, units=units, params=params, origin=origin)
    ph = spec.get("placeholder", "")
    m.placeholder = ("a stand-in, not the maker's model" if ph is True else str(ph or "")).strip()
    if kind != "subckt":
        m.text = f"{kind} {sorted(params.items())} {units}"      # what a change to it would change
    if kind == "subckt":
        if "spice" in spec:
            m.text = spec["spice"].strip() + "\n"
            m.source = "inline"
        elif "file" in spec:
            f = (base / spec["file"]).resolve()
            if not f.exists():
                raise ModelError(f"model {key!r} in {origin}: file {spec['file']} not found")
            m.text = f.read_text(encoding="utf-8", errors="replace")
            m.source = spec["file"]
        else:
            raise ModelError(f"model {key!r} in {origin}: a subckt needs `file` or `spice`")
        m.dialect = spec.get("dialect") or ("pspice" if _PSPICE.search(m.text) else "spice")
        if m.dialect not in ("spice", "pspice"):
            raise ModelError(f"model {key!r} in {origin}: dialect {m.dialect!r} is not spice or pspice")
        if m.dialect == "pspice":
            m.text, m.notes = pspice_fixes(m.text)
        names = re.findall(r"^\s*\.subckt\s+(\S+)", m.text, flags=re.I | re.M)
        m.name = spec.get("name") or (names[0] if len(names) == 1 else "")
        if not m.name:
            raise ModelError(f"model {key!r} in {origin}: say which subckt with `name` ({', '.join(names) or 'none found'})")
        if m.name.lower() not in (n.lower() for n in names):
            raise ModelError(f"model {key!r} in {origin}: no `.subckt {m.name}` in its file")
    return m


class Library:
    def __init__(self):
        self.entries = {}

    def add_table(self, table, origin, base):
        for key, spec in table.items():
            self.entries[key] = _entry(key, spec, origin, Path(base))

    def add_folder(self, folder):
        f = Path(folder) / "models.toml"
        if not f.exists():
            raise ModelError(f"model library {folder}: no models.toml in it")
        self.add_table(tomllib.loads(f.read_text(encoding="utf-8")).get("models", {}), str(f), Path(folder))

    def find(self, part):
        for key in (part.mpn, part.lib, part.value):
            if key and key in self.entries:
                return self.entries[key]
        return None


def element(part, model, node):
    """The deck lines for one part, and the subckt texts they need. `node(net)` names a net in the deck.
    Returns (lines, {subckt name: text}, why it was left out or None)."""
    def pins(unit):
        missing = [p for p in unit if p not in part.pins]
        if missing:
            raise ModelError(f"{part.ref}: the model ({model.origin if model else 'built in'}) names pin "
                             f"{', '.join(missing)}, which the symbol does not have (it has {', '.join(sorted(part.pins))})")
        return [node(part.pins[p]) for p in unit]

    if model is None:
        v = parse(part.value)
        if part.prefix in ("R", "C", "L") and v is not None and set(part.pins) >= {"1", "2"}:
            a, b = pins(["1", "2"])
            if part.prefix == "R":
                return [f"R{part.ref} {a} {b} {spice(max(v, 1e-4))}"], {}, None
            if v == 0:
                return [], {}, "zero value"
            return [f"{part.prefix}{part.ref} {a} {b} {spice(v)}"], {}, None
        return [], {}, "no model"
    if model.kind == "open":
        return [], {}, None
    lines, subckts = [], {}
    for i, unit in enumerate(model.units):
        tag = f"{part.ref}{chr(ord('A') + i)}" if len(model.units) > 1 else part.ref
        n = pins(unit)
        if model.kind == "short":
            lines.append(f"R{tag} {n[0]} {n[1]} 1e-4")
        elif model.kind in ("res", "cap", "ind"):
            key = {"res": "ohm", "cap": "farad", "ind": "henry"}[model.kind]
            val = model.params.get(key, parse(part.value))
            if val is None:
                raise ModelError(f"{part.ref}: a {model.kind} model needs `{key}` (or a value on the symbol)")
            lines.append(f"{'RCL'[('res', 'cap', 'ind').index(model.kind)]}{tag} {n[0]} {n[1]} {spice(float(val))}")
            if model.kind == "ind" and "ohm" in model.params:
                lines[-1] = f"L{tag} {n[0]} {tag}_dcr {spice(float(val))}"
                lines.append(f"R{tag}_dcr {tag}_dcr {n[1]} {spice(float(model.params['ohm']))}")
        elif model.kind == "opamp":
            p = " ".join(f"{k}={spice(float(v))}" for k, v in model.params.items())
            lines.append(f"X{tag} {' '.join(n)} KS_OPAMP" + (f" {p}" if p else ""))
            subckts["KS_OPAMP"] = BUILTIN["KS_OPAMP"]
        else:
            p = " ".join(f"{k}={v}" for k, v in model.params.items())
            lines.append(f"X{tag} {' '.join(n)} {model.name}" + (f" {p}" if p else ""))
            subckts[model.name] = model.text
    return lines, subckts, None
