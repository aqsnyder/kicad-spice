"""Run a sidecar's circuits and write a study record for each.

The record is the one kicad-physics writes (its report module is reused): report.md, report.html,
summary.json, a PNG per analysis, and inputs/ with the sidecar, the model files and the deck of each run,
so the study can be read without the tool and run again with plain ngspice.
"""
import datetime
import re
import shutil
import tomllib
from pathlib import Path

from kicad_physics.report import Record, git_state, sha256, previous, when

from . import __version__, plot
from . import models as M
from . import netlist as N
from . import sim
from .values import human

SCHEMA = 1
UNITS = {"v": "V", "peak_db": "dB", "gain_db": "dB", "peak_hz": "Hz", "f_low": "Hz", "f_high": "Hz",
         "phase_deg": "°", "max": "V", "min": "V", "pp": "V", "mean": "V", "rms": "V", "final": "V",
         "onoise_rms": "V rms", "inoise_rms": "V rms"}
WORDS = {"v": "voltage", "peak_db": "peak gain", "peak_hz": "frequency of the peak", "gain_db": "gain",
         "phase_deg": "phase", "f_low": "low corner", "f_high": "high corner", "max": "highest", "min": "lowest",
         "pp": "peak to peak", "mean": "mean", "rms": "RMS", "final": "final value",
         "onoise_rms": "output noise", "inoise_rms": "input-referred noise"}


def slug(text):
    return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-") or "circuit"


def load_sidecar(path):
    path = Path(path)
    cfg = tomllib.loads(path.read_text(encoding="utf-8"))
    lib = M.Library()
    for folder in cfg.get("libraries", []):
        lib.add_folder((path.parent / folder).resolve())
    lib.add_table(cfg.get("models", {}), str(path), path.parent)
    return cfg, lib


def fmt(value, measure):
    if value is None:
        return "not found"
    u = UNITS.get(measure, "")
    if u == "dB" or u == "°":
        return f"{value:.2f} {u}"
    if u == "Hz":
        return human(value, "Hz")
    return human(value, u.split()[0]) + (" rms" if u.endswith("rms") else "")


def _check_text(ch):
    w = WORDS.get(ch["measure"], ch["measure"])
    where = f" at `{ch['probe']}`" if "probe" in ch else ""
    at = f" at {human(float(ch['at']), 'Hz')}" if "at" in ch else ""
    span = ""
    if "from" in ch or "to" in ch:
        span = f" from {ch.get('from', 'start')} s" + (f" to {ch['to']} s" if "to" in ch else "")
    return f"{w}{where}{at}{span}"


def run_circuit(nl, lib, circuit, sidecar, out_dir, command=None):
    """Run every analysis of one circuit and write its record. Returns the summary."""
    rec = Record(out_dir)
    before = previous(out_dir)
    deck = sim.build(nl, lib, circuit, base=Path(sidecar).parent)
    blocks, results, failed = [], [], 0
    held = ", ".join(f"`{k}` = {v}" for k, v in circuit.get("sources", {}).items()) or "none"
    head = [("Parts in the circuit", str(len(deck.parts))),
            ("Sheets", ", ".join(f"`{s}`" for s in circuit.get("sheets", [])) or "–"),
            ("Held by sources", held),
            ("Nets shared with parts outside, left open", ", ".join(f"`{b}`" for b in deck.boundary) or "none")]
    if deck.compat:
        head.append(("ngspice mode", f"`ngbehavior={deck.compat}` (vendor models written for PSpice)"))
    for n in deck.notes:
        head.append(("Model note", n))
    if deck.left_out:
        head.append(("Left out (no model)", ", ".join(f"{r} ({nl.parts[r].mpn or nl.parts[r].value})"
                                                       for r, why in deck.left_out.items())))
    for a in circuit.get("analysis", []):
        name = a.get("name", a["type"])
        stem = slug(name)
        try:
            res = sim.run(nl, lib, circuit, a, workdir=rec.dir / ".work", base=Path(sidecar).parent)
        except sim.SimError as e:
            failed += 1
            results.append({"name": name, "type": a["type"], "error": str(e)})
            blocks += [("h", name), ("status", False, "ngspice did not finish this run"), ("p", f"`{e}`")]
            continue
        rec.save(f"inputs/{stem}.cir", res.deck.text.replace("{out}", stem))
        if res.deck.compat:
            rec.save("inputs/.spiceinit", sim.spiceinit(res.deck.compat))
        checks, rows, marks = [], [], []
        for ch in a.get("checks", []):
            v = sim.measure(res, ch)
            ok, limit = sim.judge(v, ch)
            failed += ok is False
            checks.append({**{k: ch[k] for k in ("probe", "measure", "at", "from", "to", "min", "max") if k in ch},
                           "value": v, "unit": UNITS.get(ch["measure"], ""), "passed": ok})
            rows.append([_check_text(ch), fmt(v, ch["measure"]), limit or "–",
                         "–" if ok is None else ("✓" if ok else "✗")])
            if a["type"] == "ac" and v is not None and ch["measure"] in ("f_low", "f_high", "peak_hz"):
                marks.append((v, f"{WORDS[ch['measure']]} {human(v, 'Hz')}"))
        if a["type"] == "op":
            for p, v in res.y.items():
                if not any(c.get("probe") == p for c in checks):
                    rows.append([f"voltage at `{p}`", fmt(v, "v"), "–", "–"])
        entry = {"name": name, "type": a["type"], "checks": checks}
        if a["type"] == "op":
            entry["voltages"] = res.y
        if a["type"] == "noise":
            entry.update({k: v for k, v in res.extra.items() if k != "contributors"})
            parts = res.extra.get("contributors", [])
            entry["contributors"] = [{"part": p, "onoise_rms": v, "share": round(f, 4)} for p, v, f in parts]
            for k in ("onoise_rms", "inoise_rms"):
                if not any(c["measure"] == k for c in checks):
                    rows.append([WORDS[k], fmt(res.extra[k], k), "–", "–"])
        blocks.append(("h", name))
        blocks.append(("p", _describe(a)))
        if rows:
            blocks.append(("table", ["Measure", "Result", "Limit", ""], rows))
        if a["type"] == "noise" and entry.get("contributors"):
            top = entry["contributors"][:8]
            blocks.append(("p", "Where the output noise comes from (each part's share of the noise power):"))
            blocks.append(("table", ["Part", "Output noise", "Share"],
                           [[c["part"], fmt(c["onoise_rms"], "onoise_rms"), f"{100 * c['share']:.1f} %"] for c in top]))
        fig = None
        if a["type"] == "ac":
            fig = f"{stem}.png"
            plot.ac(res, marks, rec.dir / fig, name)
        elif a["type"] == "tran":
            fig = f"{stem}.png"
            plot.tran(res, rec.dir / fig, name)
        elif a["type"] == "noise":
            fig = f"{stem}.png"
            plot.noise(res, rec.dir / fig, name)
        if fig:
            rec.saved.add(rec.dir / fig)
            blocks.append(("img", fig, name))
        results.append(entry)
    shutil.rmtree(rec.dir / ".work", ignore_errors=True)
    limits = sum(1 for r in results for c in r.get("checks", []) if c["passed"] is not None)
    ok = failed == 0
    status = (f"{'All' if ok else failed} of {limits} limit{'s' if limits != 1 else ''} "
              f"{'met' if ok else 'not met or not run'}") if limits or failed else "No limits set: numbers only"
    src = Path(nl.source)
    prov = {"schema": SCHEMA, "tool": {"name": "kicad-spice", "version": __version__},
            "generated": datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "schematic": {"file": src.name, "sha256": sha256(src), "git": git_state(src)},
            "sidecar": {"file": Path(sidecar).name, "sha256": sha256(sidecar)},
            "simulator": sim.ngspice_version(), "netlist_tool": nl.tool or None}
    if command:
        prov["command"] = command
    rec.save(f"inputs/{Path(sidecar).name}", Path(sidecar).read_bytes())
    prov_rows = [("Schematic", f"`{src.name}` (SHA-256 `{prov['schematic']['sha256'][:16]}…`)")]
    g = prov["schematic"]["git"]
    if g:
        prov_rows.append(("Schematic commit", f"`{g['commit'][:12]}`" + (", plus uncommitted changes" if g["dirty"] else "")))
    prov_rows += [("Sidecar", f"`{Path(sidecar).name}`"), ("Simulator", prov["simulator"]),
                  ("Tool", f"kicad-spice {__version__}"), ("Run at", when(prov["generated"]))]
    if before and before.get("schematic", {}).get("sha256") not in (None, prov["schematic"]["sha256"]):
        prov_rows.append(("Since the last record", f"the schematic has changed (last record {when(before.get('generated'))})"))
    blocks = ([("status", ok, status), ("table", ["Circuit", ""], head)] + blocks +
              [("h", "Where this came from"), ("table", ["", ""], prov_rows),
               ("p", "Each run's deck is in `inputs/`: `ngspice -b <deck>.cir`, run inside `inputs/`, repeats it without "
                     "this tool" + (" (the `.spiceinit` there sets the PSpice mode)." if deck.compat else "."))])
    summary = {**prov, "circuit": circuit.get("name"), "passed": ok, "parts": deck.parts,
               "left_out": deck.left_out, "boundary": deck.boundary, "nodes": deck.nodes, "analyses": results}
    rec.write(f"{circuit.get('name', 'Circuit')}: circuit simulation", blocks, summary)
    return summary


def run(schematic, sidecar=None, out=None, only=None, netlist_xml=None, command=None):
    schematic = Path(schematic)
    sidecar = Path(sidecar) if sidecar else schematic.with_suffix(".spice.toml")
    cfg, lib = load_sidecar(sidecar)
    nl = N.load(netlist_xml) if netlist_xml else N.load(schematic)
    if netlist_xml:
        nl.source = str(schematic)
    base = Path(out) if out else schematic.with_suffix(".spice")
    done = []
    for c in cfg.get("circuit", []):
        if only and only.lower() not in c.get("name", "").lower():
            continue
        done.append((c, run_circuit(nl, lib, c, sidecar, base / slug(c.get("name", "circuit")), command)))
    if not done:
        raise SystemExit(f"no circuit in {sidecar}" + (f" matches {only!r}" if only else ""))
    return base, done


def _describe(a):
    t = a["type"]
    p = a.get("params")
    extra = (" Parameters: " + ", ".join(f"`{k}` = {v}" for k, v in p.items()) + ".") if p else ""
    if t == "op":
        return "Operating point (DC bias)." + extra
    if t == "ac":
        return (f"Small-signal sweep from {human(float(a['from']), 'Hz')} to {human(float(a['to']), 'Hz')}, "
                f"{int(a.get('points', 50))} points a decade." + extra)
    if t == "tran":
        return f"Transient run to {human(float(a['stop']), 's')}." + extra
    where = f"`{a['output']}`"
    return (f"Noise at {where} from {human(float(a['from']), 'Hz')} to {human(float(a['to']), 'Hz')}, "
            f"integrated over that band." + extra)
