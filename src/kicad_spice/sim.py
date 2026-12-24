"""A circuit cut out of the schematic, turned into a deck, run in ngspice and measured.

A sidecar names circuits; each is a set of the schematic's parts (by sheet or by reference) with the
nets that leave it held by sources, and a list of analyses. Each analysis is one ngspice run, so each can
set its own parameters (a signal amplitude, a supply voltage, a corner).
"""
import dataclasses
import json
import math
import os
import re
import shutil
import subprocess
import tempfile
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np

from . import models as M
from .values import parse, spice

GROUND_NAMES = ("GND", "GNDA", "AGND", "0")
TYPES = ("op", "ac", "tran", "noise")
MEASURES = {
    "op": ("v",),
    "ac": ("peak_db", "peak_hz", "gain_db", "phase_deg", "f_low", "f_high"),
    "tran": ("max", "min", "pp", "mean", "rms", "final"),
    "noise": ("onoise_rms", "inoise_rms"),
}


class SimError(RuntimeError):
    pass


@dataclass
class Deck:
    text: str
    nodes: dict                       # net name -> deck node
    parts: list                       # refs in the deck
    left_out: dict                    # ref -> why
    boundary: list                    # nets shared with parts outside the circuit, and not held by a source
    held: dict                        # net -> source spec
    compat: str = ""                  # ngspice compatibility mode the deck needs ("ps"), or ""
    notes: list = dataclasses.field(default_factory=list)


def node_namer(ground):
    names, used = {}, set()

    def node(net):
        if net in ground:
            return "0"
        if net not in names:
            base = "n_" + (re.sub(r"[^A-Za-z0-9]+", "_", net).strip("_") or "net")
            n, i = base, 2
            while n.lower() in used:
                n, i = f"{base}_{i}", i + 1
            used.add(n.lower())
            names[net] = n
        return names[net]
    return node, names


def _source(spec):
    if isinstance(spec, (int, float)):
        return f"DC {spice(float(spec))}"
    v = parse(spec)
    return f"DC {spice(v)}" if v is not None and not re.search(r"[A-Za-z]{2}", str(spec)) else str(spec)


def parasitics(circuit, base=None):
    """{(ref, pin): (henry, ohm, where from)} for the circuit's [[circuit.parasitic]] entries: a series L and R
    put between a pin and its net. Give `henry`/`ohm`, or `from` (a kicad-physics loops summary.json) and
    `loop` (text in the loop's name) to take that loop's inductance and resistance."""
    out = {}
    for p in circuit.get("parasitic", []):
        if "pin" not in p or "." not in p["pin"]:
            raise SimError("a parasitic needs `pin` as REF.PIN")
        ref, pin = p["pin"].rsplit(".", 1)
        if "from" in p:
            f = Path(base or ".") / p["from"]
            try:
                loops = json.loads(f.read_text(encoding="utf-8"))["loops"]
            except (OSError, ValueError, KeyError) as e:
                raise SimError(f"parasitic on {p['pin']}: cannot read loops from {f}: {e}")
            hits = [lp for lp in loops if str(p.get("loop", "")).lower() in lp["name"].lower()]
            if len(hits) != 1:
                raise SimError(f"parasitic on {p['pin']}: `loop` {p.get('loop')!r} matches {len(hits)} loops in {f.name}")
            lp = hits[0]
            out[(ref, pin)] = (lp["L_nH"] * 1e-9, (lp.get("R_mOhm") or 0) * 1e-3,
                               f"loop {lp['name']!r} from {f.name}: {lp['L_nH']} nH, {lp.get('R_mOhm')} mOhm")
        else:
            out[(ref, pin)] = (float(p.get("henry", 0)), float(p.get("ohm", 0)), "given in the sidecar")
    return out


def build(netlist, library, circuit, analysis=None, net_of=None, base=None):
    """The deck for `circuit` (a sidecar [[circuit]] table), with `analysis`'s parameters and control block
    when it is given."""
    net_of = net_of or netlist.pin_net
    refs = netlist.select(circuit.get("sheets", ()), circuit.get("refs", ()), circuit.get("exclude", ()))
    if not refs:
        raise SimError(f"circuit {circuit.get('name')!r}: no parts on {circuit.get('sheets')} {circuit.get('refs')}")
    ground = set(circuit.get("ground", [g for g in GROUND_NAMES if g in netlist.nets]))
    node, names = node_namer(ground)
    held = {net_of(k): v for k, v in circuit.get("sources", {}).items()}
    if analysis:
        held.update({net_of(k): v for k, v in analysis.get("sources", {}).items()})
    lines, subckts, left_out, used = [], {}, {}, []
    dialects, notes = set(), []
    series = parasitics(circuit, base)
    fit = set(circuit.get("fit", ())) | set((analysis or {}).get("fit", ()))
    values = {**circuit.get("values", {}), **(analysis or {}).get("values", {})}
    for ref in values:
        if ref not in netlist.parts:
            raise SimError(f"`values` names {ref}, which the schematic does not have")
    for ref in refs:
        part = netlist.parts[ref]
        if part.dnp and ref not in fit:
            left_out[ref] = "DNP"
            continue
        if part.excluded_from_sim():
            left_out[ref] = "excluded from simulation"
            continue
        if ref in values:
            part = dataclasses.replace(part, value=str(values[ref]))
        mine = {pin: v for (r, pin), v in series.items() if r == ref}
        if mine:
            part = dataclasses.replace(part, pins=dict(part.pins))
            for pin, (henry, ohm, why) in mine.items():
                if pin not in part.pins:
                    raise SimError(f"parasitic on {ref}.{pin}: {ref} has no pin {pin}")
                net, inner = part.pins[pin], f"{ref}_{pin}_layout"
                part.pins[pin] = inner
                mid = f"{inner}_r"
                lines.append(f"* layout in series with {ref}.{pin}: {why}")
                lines.append(f"Lpar_{ref}_{pin} {node(inner)} {node(mid)} {spice(henry)}")
                lines.append(f"Rpar_{ref}_{pin} {node(mid)} {node(net)} {spice(max(ohm, 1e-6))}")
        model = library.find(part)
        l, s, why = M.element(part, model, node)
        if model is not None and l:
            dialects.add(model.dialect)
            notes += [f"{model.key}: {n}" for n in model.notes if f"{model.key}: {n}" not in notes]
        if why:
            left_out[ref] = why
            continue
        if l:
            used.append(ref)
        lines += l
        subckts.update(s)
    inside = set(refs)          # a part modelled as open is still in the circuit; only its pins carry nothing
    touched = {net for r in used for net in netlist.parts[r].pins.values()}
    boundary = sorted(n for n in touched if n not in ground and n not in held
                      and any(r not in inside and r in netlist.parts and netlist.parts[r].prefix not in ("TP",)
                              for r, _ in netlist.nets.get(n, [])))
    src = [f"V_{node(net)} {node(net)} 0 {_source(spec)}" for net, spec in held.items() if net not in ground]
    out = [f"* {circuit.get('name', 'circuit')}: {len(used)} parts from {Path(netlist.source).name}",
           *([f".option rshunt={spice(float(circuit['rshunt']))}"] if "rshunt" in circuit else []), ""]
    params = dict(circuit.get("params", {}))
    if analysis:
        params.update(analysis.get("params", {}))
    out += [f".param {k}={v}" for k, v in params.items()]
    out += ["", "* parts"] + lines + ["", "* sources"] + src + ["", "* models"]
    out += [t.rstrip() for t in subckts.values()]
    out += [ln for ln in circuit.get("spice", "").splitlines()]
    if analysis:
        out += ["", ".control"] + control(analysis, node, net_of) + [".endc"]
    out += [".end", ""]
    # psa, not ps: ps translates only .include files, and a deck carries its models inline
    compat = circuit.get("compat", "psa" if "pspice" in dialects else "")
    return Deck(text="\n".join(out), nodes=dict(names), parts=used, left_out=left_out, boundary=boundary, held=held,
                compat=compat, notes=notes)


def spiceinit(compat):
    """The .spiceinit that sets ngspice's compatibility mode; ngspice reads it from the folder it runs in."""
    return f"set ngbehavior={compat}\n" if compat else ""


def _probes(analysis, net_of):
    probes = analysis.get("probes") or sorted({c["probe"] for c in analysis.get("checks", []) if "probe" in c})
    return [(p, net_of(p)) for p in probes]


def control(a, node, net_of):
    t = a.get("type")
    if t not in TYPES:
        raise SimError(f"analysis {a.get('name')!r}: type {t!r} is not one of {', '.join(TYPES)}")
    probes = [node(n) for _, n in _probes(a, net_of)]
    if not probes and t != "noise":
        raise SimError(f"analysis {a.get('name')!r}: give `probes` (nets or REF.PIN) or checks with a probe")
    c = ["set filetype=ascii", "set wr_singlescale", "set wr_vecnames", "set noaskquit"]
    if t == "op":
        c += ["op", "wrdata {out}.op " + " ".join(f"v({p})" for p in probes)]
    elif t == "ac":
        c += [f"ac dec {int(a.get('points', 50))} {spice(float(a['from']))} {spice(float(a['to']))}",
              "wrdata {out}.ac " + " ".join(f"vm({p}) vp({p})" for p in probes)]
    elif t == "tran":
        step = a.get("step") or float(a["stop"]) / 2000
        c += [f"tran {spice(float(step))} {spice(float(a['stop']))}"
              + (f" 0 {spice(float(a['max_step']))}" if "max_step" in a else ""),
              "wrdata {out}.tran " + " ".join(f"v({p})" for p in probes)]
    else:
        out = node(net_of(a["output"]))
        src = a["input_source"] if "input_source" in a else f"V_{node(net_of(a['input']))}"
        c += [f"noise v({out}) {src} dec {int(a.get('points', 50))} {spice(float(a['from']))} {spice(float(a['to']))} 1",
              "setplot noise1", "wrdata {out}.nsd onoise_spectrum inoise_spectrum",
              "setplot noise2", "wrdata {out}.ntot onoise_total inoise_total", "print all > {out}.nparts"]
    return c + ["quit"]


def ngspice():
    exe = os.environ.get("NGSPICE") or shutil.which("ngspice")
    if not exe:
        raise SimError("ngspice is not on the PATH (install it, or set NGSPICE to its path)")
    return exe


def ngspice_version():
    try:
        r = subprocess.run([ngspice(), "-v"], capture_output=True, text=True, timeout=30)
        m = re.search(r"ngspice-(\S+)", r.stdout + r.stderr)
        return f"ngspice {m.group(1)}" if m else "ngspice"
    except (OSError, SimError):
        return "ngspice"


def _read(path):
    rows = Path(path).read_text().split("\n")
    head = rows[0].split()
    data = np.array([[float(x) for x in r.split()] for r in rows[1:] if r.strip()], dtype=float)
    return head, data.reshape(-1, len(head))


@dataclass
class Result:
    analysis: dict
    deck: Deck
    x: np.ndarray = None              # frequency or time
    y: dict = field(default_factory=dict)    # probe -> values (ac: complex)
    extra: dict = field(default_factory=dict)
    log: str = ""


def run(netlist, library, circuit, analysis, workdir=None, base=None):
    deck = build(netlist, library, circuit, analysis, base=base)
    tmp = Path(workdir or tempfile.mkdtemp(prefix="kicad-spice-"))
    tmp.mkdir(parents=True, exist_ok=True)
    stem = re.sub(r"[^A-Za-z0-9]+", "_", analysis.get("name", "run")).strip("_") or "run"
    text = deck.text.replace("{out}", stem)
    (tmp / f"{stem}.cir").write_text(text)
    init = tmp / ".spiceinit"
    if deck.compat:
        init.write_text(spiceinit(deck.compat))
    elif init.exists():
        init.unlink()
    r = subprocess.run([ngspice(), "-b", f"{stem}.cir"], cwd=tmp, capture_output=True, text=True,
                       timeout=float(analysis.get("timeout_s", 600)))
    log = r.stdout + r.stderr
    t = analysis["type"]
    ext = {"op": "op", "ac": "ac", "tran": "tran", "noise": "nsd"}[t]
    if not (tmp / f"{stem}.{ext}").exists():
        bad = [ln for ln in log.splitlines() if re.search(r"error|fail|singular|abort|too small", ln, re.I)]
        raise SimError(f"ngspice did not finish {analysis.get('name')!r}:\n" + "\n".join((bad or log.splitlines())[-15:]))
    res = Result(analysis=analysis, deck=deck, log=log)
    probes = _probes(analysis, netlist.pin_net)
    head, d = _read(tmp / f"{stem}.{ext}")
    if t == "op":
        res.y = {p: float(d[0, 1 + i]) for i, (p, _) in enumerate(probes)}
    elif t == "ac":
        res.x = d[:, 0]
        res.y = {p: d[:, 1 + 2 * i] * np.exp(1j * d[:, 2 + 2 * i]) for i, (p, _) in enumerate(probes)}
    elif t == "tran":
        res.x = d[:, 0]
        res.y = {p: d[:, 1 + i] for i, (p, _) in enumerate(probes)}
    else:
        res.x = d[:, 0]
        res.y = {"onoise": d[:, 1], "inoise": d[:, 2]}
        _, tot = _read(tmp / f"{stem}.ntot")
        res.extra = {"onoise_rms": float(tot[0, -2]), "inoise_rms": float(tot[0, -1])}
        if (tmp / f"{stem}.nparts").exists():
            res.extra["contributors"] = contributors((tmp / f"{stem}.nparts").read_text())
    return res


def contributors(text):
    """Output noise by schematic part, from ngspice's per-device noise totals: [(part, V rms, share)],
    loudest first. A part's devices (everything inside its subcircuit) are summed in power. The part
    name is the element name less its type letter, so XU3A is U3A and RR6 is R6."""
    power = {}
    for name, value in re.findall(r"(?m)^onoise_total_(\S+)\s*=\s*([-+0-9.eE]+)", text):
        if re.search(r"_(thermal|flicker|1overf|shot|id|rd|rs|rg|rb|rc|re|ibb|ibc|ibe)$", name, re.I):
            continue                                       # parts of a device already in its own total
        top = name.split(".")[1] if "." in name else name
        part = top[1:].upper() if len(top) > 1 else top.upper()
        power[part] = power.get(part, 0.0) + float(value) ** 2
    total = sum(power.values()) or 1.0
    return [(k, math.sqrt(v), v / total) for k, v in sorted(power.items(), key=lambda kv: -kv[1])]


def _interp_log(x, y, at):
    return float(np.interp(math.log10(at), np.log10(x), y))


def _crossing(x, db, level, lo, hi, downward):
    """Frequency where db crosses `level` between indices lo..hi, interpolated in log f."""
    seg = range(lo, hi) if not downward else range(lo, hi)
    for i in seg:
        a, b = db[i], db[i + 1]
        if (a - level) * (b - level) <= 0 and a != b:
            f = (level - a) / (b - a)
            return float(10 ** (math.log10(x[i]) + f * (math.log10(x[i + 1]) - math.log10(x[i]))))
    return None


def measure(res, check):
    """The number a check asks for, or None when the run does not have it (a corner outside the sweep)."""
    t, m = res.analysis["type"], check["measure"]
    if m not in MEASURES[t]:
        raise SimError(f"{res.analysis.get('name')!r}: measure {m!r} is not one of {', '.join(MEASURES[t])} for {t}")
    if t == "noise":
        return res.extra[m]
    y = res.y[check["probe"]]
    if t == "op":
        return y
    if t == "ac":
        db = 20 * np.log10(np.maximum(np.abs(y), 1e-30))
        k = int(np.argmax(db))
        if m == "peak_db":
            return float(db[k])
        if m == "peak_hz":
            return float(res.x[k])
        if m == "gain_db":
            return _interp_log(res.x, db, float(check["at"]))
        if m == "phase_deg":
            return _interp_log(res.x, np.degrees(np.unwrap(np.angle(y))), float(check["at"]))
        level = db[k] - float(check.get("below_peak_db", 3.0))
        if m == "f_low":
            for i in range(k - 1, -1, -1):
                if db[i] <= level:
                    return _crossing(res.x, db, level, i, i + 1, False)
            return None
        for i in range(k + 1, len(db)):
            if db[i] <= level:
                return _crossing(res.x, db, level, i - 1, i, True)
        return None
    lo, hi = float(check.get("from", res.x[0])), float(check.get("to", res.x[-1]))
    sel = (res.x >= lo) & (res.x <= hi)
    v, tt = y[sel], res.x[sel]
    if len(v) == 0:
        return None
    if m == "max":
        return float(v.max())
    if m == "min":
        return float(v.min())
    if m == "pp":
        return float(v.max() - v.min())
    if m == "final":
        return float(v[-1])
    if len(v) < 2:
        return float(v[0])
    w = np.diff(tt)
    mid = (v[1:] + v[:-1]) / 2
    if m == "mean":
        return float((mid * w).sum() / w.sum())
    return float(math.sqrt(((v[1:] ** 2 + v[:-1] ** 2) / 2 * w).sum() / w.sum()))


def judge(value, check):
    """(passed or None when the check sets no limit, text of the limit)."""
    lo, hi = check.get("min"), check.get("max")
    if lo is None and hi is None:
        return None, ""
    if value is None:
        return False, "not found in the run"
    ok = (lo is None or value >= lo) and (hi is None or value <= hi)
    return ok, " to ".join(str(x) for x in (lo, hi) if x is not None) if lo is not None and hi is not None else \
        (f"at least {lo}" if lo is not None else f"at most {hi}")
