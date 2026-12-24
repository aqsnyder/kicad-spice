"""Run a sidecar's circuits and write a study record for each.

The record is the one kicad-physics writes (its report module is reused): report.md, report.html,
summary.json, a figure per analysis and one of the schematic sheets, and inputs/ with the sidecar and
the deck of each run, so the study can be read without the tool and run again with plain ngspice.
"""
import datetime
import hashlib
import re
import shutil
import tomllib
from pathlib import Path

from kicad_physics.report import Record, git_state, previous, sha256, when

from . import __version__, plot, sheets
from . import models as M
from . import netlist as N
from . import schematic as S
from . import sim
from .values import human

SCHEMA = 1
CHECK = "spice"
UNITS = {"v": "V", "peak_db": "dB", "gain_db": "dB", "peak_hz": "Hz", "f_low": "Hz", "f_high": "Hz",
         "phase_deg": "°", "max": "V", "min": "V", "pp": "V", "mean": "V", "rms": "V", "final": "V",
         "onoise_rms": "V rms", "inoise_rms": "V rms"}
WORDS = {"v": "voltage", "peak_db": "peak gain", "peak_hz": "frequency of the peak", "gain_db": "gain",
         "phase_deg": "phase", "f_low": "low corner", "f_high": "high corner", "max": "highest", "min": "lowest",
         "pp": "peak to peak", "mean": "mean", "rms": "RMS", "final": "final value",
         "onoise_rms": "output noise", "inoise_rms": "input-referred noise"}
LOG_UNITS = ("dB", "°")         # moves in these are given as a difference, all others as a percentage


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


def schematic_files(root):
    """The root schematic, any other top sheets of its project (KiCad 10 and 11) and every sheet file below them,
    found by following each sheet's Sheetfile."""
    names, top, _ = S.project(root)
    seen, todo = [], [file for file, _, _ in top]
    while todo:
        f = todo.pop(0)
        if f in seen or not f.is_file():
            continue
        seen.append(f)
        text = f.read_text(encoding="utf-8", errors="replace")
        todo += [f.parent / S.sheet_file(m, names) for m in re.findall(r'\(property\s+"Sheet ?file"\s+"([^"]+)"', text)]
    return seen


def schematic_hash(root):
    """One checksum over the root schematic and all its sheet files: a change on any sheet changes it."""
    root = Path(root)
    if root.suffix != ".kicad_sch":
        return sha256(root)
    h = hashlib.sha256()
    for f in sorted(schematic_files(root), key=lambda p: p.name):
        h.update(f.name.encode() + b"\0" + sha256(f).encode() + b"\n")
    return h.hexdigest()


def models_hash(models):
    return hashlib.sha256("".join(sorted(m.text + repr(sorted(m.params.items())) for m in models)).encode()).hexdigest()


def fmt(value, measure):
    if value is None:
        return "not found"
    u = UNITS.get(measure, "")
    if u in LOG_UNITS:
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


def _key(analysis, ch):
    return "|".join(str(x) for x in (analysis, ch.get("probe", ""), ch["measure"], ch.get("at", ""),
                                     ch.get("from", ""), ch.get("to", "")))


def moved(before, after_value, measure):
    """How a value moved since the last record, in words: '+0.12 dB', '-3.4 %', 'same', or 'new'."""
    if before is None:
        return "new"
    if after_value is None or before.get("value") is None:
        return "same" if after_value is None and before.get("value") is None else "changed"
    a, b = after_value, before["value"]
    if UNITS.get(measure, "") in LOG_UNITS:
        d = a - b
        return "same" if abs(d) < 0.005 else f"{d:+.2f} {UNITS[measure]}"
    if b == 0:
        return "same" if a == 0 else "changed"
    pct = 100 * (a - b) / abs(b)
    return "same" if abs(pct) < 0.05 else f"{pct:+.1f} %"


def _describe(a):
    t = a["type"]
    extra = ""
    if a.get("params"):
        extra += " Parameters: " + ", ".join(f"`{k}` = {v}" for k, v in a["params"].items()) + "."
    if a.get("sources"):
        extra += " Sources for this run: " + ", ".join(f"`{k}` = {v}" for k, v in a["sources"].items()) + "."
    if a.get("values"):
        extra += " Values changed for this run: " + ", ".join(f"{k} = {v}" for k, v in a["values"].items()) + "."
    if a.get("fit"):
        extra += " Fitted for this run although marked DNP: " + ", ".join(a["fit"]) + "."
    if t == "op":
        return "The DC operating point: every capacitor open, every inductor shorted." + extra
    if t == "ac":
        return (f"A small-signal sweep from {human(float(a['from']), 'Hz')} to {human(float(a['to']), 'Hz')}, "
                f"{int(a.get('points', 50))} points a decade, linearised about the operating point. "
                "Gain is the probe's voltage for 1 V of AC on the sources that carry it." + extra)
    if t == "tran":
        return f"A transient run from 0 to {human(float(a['stop']), 's')}." + extra
    return (f"Noise at `{a['output']}` from {human(float(a['from']), 'Hz')} to {human(float(a['to']), 'Hz')}, "
            "integrated over that band, with each part's share of it." + extra)


def _caption(a):
    return {"op": "each probed node's DC voltage against the held supplies",
            "ac": "gain and phase at each probe, with the 3 dB band and the limits",
            "tran": "the waveform at each probe, with the window the measures look at",
            "noise": "noise density, and each part's share of the output noise"}[a["type"]]


def _model_text(part, model):
    if model is None:
        return "built in" if part.prefix in ("R", "C", "L") else "none"
    if model.kind == "subckt":
        return f"`{model.name}` from `{model.source}`" + (" (PSpice)" if model.dialect == "pspice" else "")
    if model.kind == "opamp":
        p = ", ".join(f"{k} {v}" for k, v in model.params.items())
        return "built-in single-pole op amp" + (f" ({p})" if p else "")
    if model.kind == "open":
        return "left open"
    words = {"short": "short", "res": "resistor", "cap": "capacitor", "ind": "inductor"}[model.kind]
    return words + (f" ({', '.join(f'{k} {v}' for k, v in model.params.items())})" if model.params else "")


def _part_of(name, refs):
    """The ref in `refs` a noise contributor belongs to: U3A, a unit of U3, belongs to U3. Else None."""
    if name in refs:
        return name
    return next((r for r in refs if name.startswith(r) and name[len(r):].isalpha()), None)


def _rails(held):
    out = {}
    for net, spec in held.items():
        if isinstance(spec, (int, float)):
            out[net] = float(spec)
            continue
        m = re.search(r"DC\s+([-+0-9.eE]+)", sim._source(spec))
        if m:
            out[net] = float(m.group(1))
    return out


def run_circuit(nl, lib, circuit, sidecar, out_dir, schematic=None, command=None):
    """Run every analysis of one circuit and write its record. Returns the summary."""
    sidecar = Path(sidecar)
    rec = Record(out_dir)
    before = previous(out_dir)
    old = {_key(a["name"], ch): ch for a in (before or {}).get("analyses", []) for ch in a.get("checks", [])}
    name = circuit.get("name", "circuit")
    deck = sim.build(nl, lib, circuit, base=sidecar.parent)
    placeholders = {}
    for ref in deck.parts:
        m = lib.find(nl.parts[ref])
        if m is not None and m.placeholder:
            placeholders[ref] = m.placeholder
    sections, results, glance, failures, errors = [], [], [], [], []
    for a in circuit.get("analysis", []):
        aname = a.get("name", a["type"])
        stem = slug(aname)
        try:
            res = sim.run(nl, lib, circuit, a, workdir=rec.dir / ".work", base=sidecar.parent)
        except sim.SimError as e:
            errors.append(aname)
            results.append({"name": aname, "type": a["type"], "error": str(e)})
            kept = ""
            try:            # keep the deck that failed, so it can be run by hand
                d = sim.build(nl, lib, circuit, a, base=sidecar.parent)
                rec.save(f"inputs/{stem}.cir", d.text.replace("{out}", stem))
                if d.compat:
                    rec.save("inputs/.spiceinit", sim.spiceinit(d.compat))
                kept = f" Its deck is `inputs/{stem}.cir`: run `ngspice -b {stem}.cir` inside `inputs/` to see ngspice's own messages."
            except (sim.SimError, M.ModelError):
                pass
            sections += [("h", aname), ("status", False, "ngspice did not finish this run"),
                         ("p", f"`{e}`"), ("p", "The operating point may not have converged (look for a floating node "
                                                "or a source missing from `sources`), or the deck is wrong." + kept)]
            glance.append([aname, "–", "ngspice did not finish", "–", "–", "✗"])
            continue
        rec.save(f"inputs/{stem}.cir", res.deck.text.replace("{out}", stem))
        if res.deck.compat:
            rec.save("inputs/.spiceinit", sim.spiceinit(res.deck.compat))
        checks, rows = [], []
        for ch in a.get("checks", []):
            v = sim.measure(res, ch)
            ok, limit = sim.judge(v, ch)
            entry = {**{k: ch[k] for k in ("probe", "measure", "at", "from", "to", "min", "max") if k in ch},
                     "value": v, "unit": UNITS.get(ch["measure"], ""), "passed": ok}
            entry["since"] = moved(old.get(_key(aname, entry)), v, ch["measure"]) if before else None
            checks.append(entry)
            if ok is False:
                failures.append(f"{_check_text(ch)} in {aname}")
            mark = "–" if ok is None else ("✓" if ok else "✗")
            rows.append([_check_text(ch), fmt(v, ch["measure"]), limit or "–", mark])
            glance.append([aname, _check_text(ch), fmt(v, ch["measure"]), limit or "–", entry["since"] or "–", mark])
        entry = {"name": aname, "type": a["type"], "checks": checks}
        fig = f"{stem}.png"
        if a["type"] == "op":
            entry["voltages"] = res.y
            rows += [[f"voltage at `{p}`", fmt(v, "v"), "–", "–"] for p, v in res.y.items()
                     if not any(c.get("probe") == p for c in checks)]
            plot.op(aname, res.y, _rails(res.deck.held), checks, rec.dir / fig)
        elif a["type"] == "ac":
            plot.ac(aname, res.x, res.y, checks, rec.dir / fig)
        elif a["type"] == "tran":
            plot.tran(aname, res.x, res.y, checks, rec.dir / fig)
        else:
            entry.update({k: v for k, v in res.extra.items() if k != "contributors"})
            parts = res.extra.get("contributors", [])
            entry["contributors"] = [{"part": p, "onoise_rms": v, "share": round(f, 4)} for p, v, f in parts]
            for k in ("onoise_rms", "inoise_rms"):
                if not any(c["measure"] == k for c in checks):
                    prev = old.get(_key(aname, {"measure": k}))
                    rows.append([WORDS[k], fmt(res.extra[k], k), "–", "–"])
                    glance.append([aname, WORDS[k], fmt(res.extra[k], k), "–",
                                   moved(prev, res.extra[k], k) if before and prev else "–", "–"])
            rows += [[f"of which from {p}", fmt(v, "onoise_rms"), f"{100 * f:.1f} % of the power", "–"]
                     for p, v, f in parts[:6]]
            entry["checks"] = checks + [{"measure": k, "value": res.extra[k], "unit": UNITS[k], "passed": None}
                                        for k in ("onoise_rms", "inoise_rms") if not any(c["measure"] == k for c in checks)]
            plot.noise(aname, res.x, res.y, res.extra["onoise_rms"], res.extra["inoise_rms"], parts, checks,
                       rec.dir / fig, a["output"], guessed={p for p, _, _ in parts if _part_of(p, placeholders)})
            guessed = sum(f for p, _, f in parts if _part_of(p, placeholders))
            if guessed > 0.5:
                entry["placeholder_share"] = round(guessed, 4)
                warn_noise = (f"{100 * guessed:.1f} % of this noise power comes from parts on placeholder models "
                              f"({', '.join(sorted({_part_of(p, placeholders) for p, _, _ in parts if _part_of(p, placeholders)}, key=N._refkey))}), "
                              "so the total is only as good as those guesses.")
            else:
                warn_noise = None
        rec.saved.add(rec.dir / fig)
        sections += [("h", aname), ("p", _describe(a)), ("img", fig, f"{aname}: {_caption(a)}")]
        if a["type"] == "noise" and warn_noise:
            sections.append(("p", f"Caution: {warn_noise}"))
        if rows:
            sections.append(("table", ["Measure", "Result", "Limit", ""], rows))
        results.append(entry)
    shutil.rmtree(rec.dir / ".work", ignore_errors=True)

    # the schematic sheets the circuit came from
    try:
        if schematic is None:
            raise sheets.NoSheet("no schematic was given")
        nums = sheets.pages(nl, circuit.get("sheets", ()), deck.parts)
        if not nums:
            raise sheets.NoSheet("the netlist names no sheet page for these parts")
        imgs = sheets.render(schematic, nums)
        page_name = {v: f"Page {v}: {k}" if v else k for k, v in nl.sheets.items()}
        sheets.figure(f"{name}: the schematic it was cut from", imgs,
                      [page_name[n] for n, _ in imgs],
                      [f"{len(deck.parts)} parts simulated", f"{len(deck.left_out)} left out",
                       f"{len(deck.held)} nets held by sources", f"{len(deck.boundary)} left open"],
                      rec.dir / "schematic.png")
        rec.saved.add(rec.dir / "schematic.png")
        sheet_block = [("img", "schematic.png", "The schematic sheets the circuit was cut from, plotted by kicad-cli")]
    except sheets.NoSheet as e:
        sheet_block = [("p", f"No figure of the schematic sheets: {e}.")]

    # parts and models
    part_rows, part_models = [], {}
    for ref in sorted([*deck.parts, *deck.left_out], key=N._refkey):
        p = nl.parts[ref]
        gone = ref in deck.left_out and (p.dnp or p.excluded_from_sim())
        m = None if gone else lib.find(p)
        if m is not None and ref in deck.parts:
            part_models[ref] = m.key
        text = "–" if gone else _model_text(p, m)
        if m is not None and m.placeholder and ref in deck.parts:
            text += f"; PLACEHOLDER: {m.placeholder}"
        part_rows.append([ref, p.value, p.mpn or "–", text, deck.left_out.get(ref, "simulated")])
    used = [lib.entries[k] for k in sorted(set(part_models.values()))]
    held = ", ".join(f"`{k}` = {v}" for k, v in circuit.get("sources", {}).items()) or "none"
    circuit_rows = [("Parts simulated", str(len(deck.parts))),
                    ("Left out", ", ".join(f"{r} ({why})" for r, why in deck.left_out.items()) or "none"),
                    ("Sheets", ", ".join(f"`{s}`" for s in circuit.get("sheets", [])) or "–"),
                    ("Nets held by sources", held),
                    ("Nets shared with parts outside, left open", ", ".join(f"`{b}`" for b in deck.boundary) or "none")]
    if circuit.get("values"):
        circuit_rows.append(("Values changed", ", ".join(f"{k} = {v}" for k, v in circuit["values"].items())))
    if circuit.get("fit"):
        circuit_rows.append(("Fitted although marked DNP", ", ".join(circuit["fit"])))
    if circuit.get("parasitic"):
        circuit_rows.append(("Layout parasitics in series with", ", ".join(f"`{p['pin']}`" for p in circuit["parasitic"])))
    if deck.compat:
        circuit_rows.append(("ngspice mode", f"`ngbehavior={deck.compat}`, for vendor models written for PSpice"))
    circuit_rows += [("Model note", n) for n in deck.notes]

    # provenance and what moved
    src = Path(nl.source)
    files = schematic_files(src) if src.suffix == ".kicad_sch" else [src]
    prov = {"schema": SCHEMA, "check": CHECK, "tool": {"name": "kicad-spice", "version": __version__},
            "generated": datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "schematic": {"file": src.name, "sha256": schematic_hash(src), "files": [f.name for f in files],
                          "git": git_state(src)},
            "sidecar": {"file": sidecar.name, "sha256": sha256(sidecar)},
            "models_sha256": models_hash(used), "simulator": sim.ngspice_version(), "netlist_tool": nl.tool or None}
    if command:
        prov["command"] = command
    rec.save(f"inputs/{sidecar.name}", sidecar.read_bytes())
    since = None
    if before:
        moves = [r for r in glance if r[4] not in ("same", "–", "new")]
        changed = [what for what, key in (("the schematic", "schematic"), ("the sidecar", "sidecar"))
                   if (before.get(key) or {}).get("sha256") != prov[key]["sha256"]]
        if before.get("models_sha256") not in (None, prov["models_sha256"]):
            changed.append("the models")
        why = (" (" + " and ".join(changed) + " changed since)") if changed else " (same schematic, sidecar and models)"
        since = {"record": before.get("generated"), "changed": changed, "moved": len(moves)}
        since_text = (f"{len(moves)} result{'s' if len(moves) != 1 else ''} moved since the record of "
                      f"{when(before.get('generated'))}{why}." if moves else
                      f"Nothing has moved since the record of {when(before.get('generated'))}{why}.")
    else:
        since_text = "This is the first record of this circuit."

    limits = sum(1 for r in results for c in r.get("checks", []) if c["passed"] is not None)
    ok = not failures and not errors
    runs = f"{len(results)} analys{'is' if len(results) == 1 else 'es'} run"
    if errors:
        status = f"{len(errors)} of {len(results)} analyses did not finish: {', '.join(errors)}"
    elif failures:
        status = f"{len(failures)} of {limits} limit{'s' if limits != 1 else ''} not met: {'; '.join(failures)}"
    elif limits:
        status = f"{runs}; " + ("its one limit is met" if limits == 1 else f"all {limits} limits met")
    else:
        status = f"{runs}; no limits are set, so the values are measurements only"
    intro = (f"{len(deck.parts)} parts of `{src.name}` simulated in {prov['simulator']}"
             + (f", cut out by sheet ({', '.join(f'`{s}`' for s in circuit['sheets'])})" if circuit.get("sheets") else "")
             + ". Each analysis is one ngspice run, with its deck in `inputs/`. The table at the end says which "
               "model each part took and why any part was left out.")
    prov_rows = [("Schematic", f"`{src.name}`" + (f" and {len(files) - 1} sheet files" if len(files) > 1 else "")),
                 ("Schematic checksum (SHA-256, all sheets)", f"`{prov['schematic']['sha256'][:16]}…`")]
    g = prov["schematic"]["git"]
    if g:
        prov_rows.append(("Schematic commit", f"`{g['commit'][:12]}`" + (", plus uncommitted changes" if g["dirty"] else "")))
    prov_rows += [("Sidecar", f"`{sidecar.name}`"), ("Models checksum", f"`{prov['models_sha256'][:16]}…`"),
                  ("Simulator", prov["simulator"]),
                  ("Netlist from", f"kicad-cli {nl.tool}" if nl.tool else "an XML netlist given with --netlist"),
                  ("Tool", f"kicad-spice {__version__}"), ("Run at", when(prov["generated"]))]
    if command:
        prov_rows.append(("Command", f"`{command}`"))
    caution = []
    if placeholders:
        named = "; ".join(f"{r} ({nl.parts[r].mpn or nl.parts[r].value}): {why}"
                          for r, why in sorted(placeholders.items(), key=lambda x: N._refkey(x[0])))
        caution = [("p", f"Placeholder models: {named}. Results that depend on these parts are estimates "
                         "until the maker's models replace them.")]
    blocks = ([("status", ok, status)] + caution + [("p", intro)] + sheet_block +
              [("h", "Results at a glance"),
               ("table", ["Analysis", "Measure", "Result", "Limit", "Since the last record", ""], glance),
               ("p", since_text)] + sections +
              [("h", "The circuit"), ("table", ["", ""], circuit_rows),
               ("table", ["Part", "Value", "Part number", "Model", "In the run"], part_rows),
               ("h", "Where this came from"), ("table", ["", ""], prov_rows),
               ("p", "Each run's deck is in `inputs/`: run `ngspice -b <deck>.cir` inside `inputs/` to repeat it "
                     "without this tool" + (" (the `.spiceinit` there sets the PSpice mode)." if deck.compat else "."))])
    summary = {**prov, "circuit": name, "status": "ok" if ok else ("error" if errors else "fail"), "passed": ok,
               "parts": deck.parts, "models": part_models, "placeholders": placeholders,
               "left_out": deck.left_out, "boundary": deck.boundary,
               "nodes": deck.nodes, "analyses": results, "since": since}
    rec.write(f"{name}: circuit simulation", blocks, summary)
    return summary


def sidecar_path(schematic, explicit=None):
    return Path(explicit) if explicit else Path(schematic).with_suffix(".spice.toml")


def record_base(schematic, out=None):
    return Path(out) if out else Path(schematic).with_suffix(".spice")


def run(schematic, sidecar=None, out=None, only=None, netlist_xml=None, command=None):
    schematic = Path(schematic)
    sidecar = sidecar_path(schematic, sidecar)
    cfg, lib = load_sidecar(sidecar)
    nl = N.load(netlist_xml or schematic, schematic=schematic)
    if netlist_xml:
        nl.source = str(schematic)
    base = record_base(schematic, out)
    done = []
    for c in cfg.get("circuit", []):
        if only and only.lower() not in c.get("name", "").lower():
            continue
        done.append((c, run_circuit(nl, lib, c, sidecar, base / slug(c.get("name", "circuit")),
                                    schematic=schematic, command=command)))
    if not done:
        raise ValueError(f"no circuit in {sidecar}" + (f" matches {only!r}" if only else ""))
    return base, done


def status(schematic, sidecar=None, out=None):
    """For each circuit of the sidecar: is there a record, did it pass, and was it made from the schematic,
    sidecar and models as they are now? Runs nothing. Returns (rows, all current and passing)."""
    schematic = Path(schematic)
    sidecar = sidecar_path(schematic, sidecar)
    cfg, lib = load_sidecar(sidecar)
    shash, chash = schematic_hash(schematic), sha256(sidecar)
    rows, ok = [], True
    for c in cfg.get("circuit", []):
        name = c.get("name", "circuit")
        prev = previous(record_base(schematic, out) / slug(name))
        if prev is None:
            rows.append({"circuit": name, "record": None, "status": None, "stale": []})
            ok = False
            continue
        stale = []
        if (prev.get("schematic") or {}).get("sha256") != shash:
            stale.append("the schematic has changed")
        if (prev.get("sidecar") or {}).get("sha256") != chash:
            stale.append("the sidecar has changed")
        keys = set((prev.get("models") or {}).values())
        if prev.get("models_sha256") and (not keys <= set(lib.entries) or
                                          models_hash([lib.entries[k] for k in sorted(keys)]) != prev["models_sha256"]):
            stale.append("a model has changed")
        ok = ok and prev.get("status") == "ok" and not stale
        rows.append({"circuit": name, "record": prev.get("generated"), "status": prev.get("status"), "stale": stale})
    return rows, ok
