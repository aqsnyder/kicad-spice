"""kicad-spice: circuit simulation from a KiCad schematic.

    kicad-spice run    board.kicad_sch      run every circuit in board.spice.toml; records in board.spice/
    kicad-spice status board.kicad_sch      are the records there, passing, and made from this schematic?
    kicad-spice parts  board.kicad_sch --sheet /Amp/ --pins   which parts, which nets, which model each takes
    kicad-spice deck   board.kicad_sch --circuit amp           the ngspice deck a circuit makes
    kicad-spice guide                       how to run a study, for a person or an agent

Exit status: 0 all well; 1 a limit not met, a run that did not finish, or for status a record that is
missing, failing or out of date; 2 the schematic, the sidecar or a model could not be used.
"""
import argparse
import json
import shlex
import shutil
import sys
import tempfile
from pathlib import Path

from kicad_physics.report import when

from . import __version__
from . import models as M
from . import netlist as N
from . import sim, study
from .values import parse

PROG = "kicad-spice"


def _parts(args):
    nl = N.load(args.netlist or args.schematic, schematic=args.schematic)
    lib = None
    side = study.sidecar_path(args.schematic, args.sidecar)
    if side.exists():
        _, lib = study.load_sidecar(side)
    for r in nl.select(args.sheet or (), args.ref or ()):
        p = nl.parts[r]
        m = lib.find(p) if lib else None
        if p.dnp:
            how = "DNP: left out"
        elif p.excluded_from_sim():
            how = "excluded from simulation: left out"
        elif m:
            how = f"{m.kind} ({m.key})"
        else:
            how = "built in" if p.prefix in ("R", "C", "L") and parse(p.value) is not None else "NO MODEL"
        print(f"{r:8} {p.value:18} {p.mpn or '':24} {p.sheet:18} {how}")
        if args.pins:
            for pin, net in sorted(p.pins.items(), key=lambda x: (len(x[0]), x[0])):
                print(f"           pin {pin:4} {p.pin_names.get(pin, ''):16} {net}")
    return 0


def _deck(args):
    side = study.sidecar_path(args.schematic, args.sidecar)
    cfg, lib = study.load_sidecar(side)
    nl = N.load(args.netlist or args.schematic, schematic=args.schematic)
    for c in cfg.get("circuit", []):
        if args.circuit.lower() in c.get("name", "").lower():
            a = next((x for x in c.get("analysis", []) if args.analysis and args.analysis.lower() in x.get("name", "").lower()), None)
            d = sim.build(nl, lib, c, a, base=side.parent)
            if d.compat:
                print(f"* run with `set ngbehavior={d.compat}` in a .spiceinit beside this deck")
            print(d.text.replace("{out}", "run"))
            return 0
    raise SystemExit(f"no circuit matches {args.circuit!r}")


def _run(args):
    out, tmp = args.out, None
    if args.no_record:
        # write into a scratch copy of the records so the deltas are still against the last record
        tmp = Path(tempfile.mkdtemp(prefix="kicad-spice-"))
        base = study.record_base(args.schematic, args.out)
        if base.exists():
            shutil.copytree(base, tmp, dirs_exist_ok=True)
        out = tmp
    try:
        base, done = study.run(args.schematic, args.sidecar, out, args.circuit, args.netlist, command=args.command)
        bad = 0
        for c, s in done:
            n = sum(1 for a in s["analyses"] for ch in a.get("checks", []) if ch["passed"] is False)
            n += sum(1 for a in s["analyses"] if "error" in a)
            bad += n
            where = "not recorded (--no-record)" if args.no_record else f"{base / study.slug(c.get('name', 'circuit'))}/report.html"
            print(f"{'✓' if not n else '✗'} {c.get('name')}: {where}")
            for a in s["analyses"]:
                if "error" in a:
                    print(f"    ✗ {a['name']}: ngspice did not finish")
                for ch in a.get("checks", []):
                    mark = {True: "✓", False: "✗", None: " "}[ch["passed"]]
                    moved = f"   ({ch['since']} since the last record)" if ch.get("since") not in (None, "same", "new") else ""
                    print(f"    {mark} {a['name']}: {study._check_text(ch)} = {study.fmt(ch['value'], ch['measure'])}{moved}")
            if s.get("since"):
                ch = s["since"]
                n = ch["moved"]
                print(f"    {'nothing' if not n else n} {'' if not n else ('result ' if n == 1 else 'results ')}moved since "
                      f"the record of {when(ch['record'])}"
                      + (f"; {' and '.join(ch['changed'])} changed" if ch["changed"] else ""))
        return 1 if bad else 0
    finally:
        if tmp:
            shutil.rmtree(tmp, ignore_errors=True)


def _status(args):
    rows, ok = study.status(args.schematic, args.sidecar, args.out)
    print("| Circuit | Recorded | Result | Record |\n|---|---|---|---|")
    for r in rows:
        if r["record"] is None:
            print(f"| {r['circuit']} | – | – | NO RECORD |")
            continue
        print(f"| {r['circuit']} | {when(r['record'])} | {'ok' if r['status'] == 'ok' else 'FAIL'} | "
              f"{'STALE: ' + ' and '.join(r['stale']) if r['stale'] else 'current'} |")
    if any(r["record"] is None or r["stale"] for r in rows):
        print(f"\nRun `{PROG} run {args.schematic}` to bring the records up to date.")
    if args.json:
        Path(args.json).write_text(json.dumps({"schema": study.SCHEMA, "check": "status", "status": "ok" if ok else "fail",
                                               "records": rows}, indent=1) + "\n", encoding="utf-8")
    return 0 if ok else 1


def _guide(args):
    from importlib import resources
    print(resources.files("kicad_spice").joinpath("guide.md").read_text(encoding="utf-8"), end="")
    return 0


def main(argv=None):
    argv = sys.argv[1:] if argv is None else list(argv)
    ap = argparse.ArgumentParser(prog=PROG, description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--version", action="version", version=f"{PROG} {__version__}")
    sub = ap.add_subparsers(dest="cmd", required=True)

    def common(p, netlist=True):
        p.add_argument("schematic", help="the project's root .kicad_sch")
        p.add_argument("--sidecar", help="default: <schematic>.spice.toml")
        if netlist:
            p.add_argument("--netlist", help="a KiCad XML netlist to read instead of exporting one with kicad-cli")

    p = sub.add_parser("run", help="run the sidecar's circuits and write a study record for each")
    common(p)
    p.add_argument("--circuit", help="only circuits whose name contains this text")
    p.add_argument("--out", help="where records go (default: <schematic>.spice/ beside it)")
    p.add_argument("--no-record", action="store_true", help="run and compare with the last record, but write nothing")
    p.set_defaults(fn=_run)
    p = sub.add_parser("status", help="are the records there, passing, and made from this schematic? runs nothing")
    common(p, netlist=False)
    p.add_argument("--out")
    p.add_argument("--json", help="also write the answer as JSON to this file")
    p.set_defaults(fn=_status)
    p = sub.add_parser("parts", help="list parts by sheet or reference and the model each would take")
    common(p)
    p.add_argument("--sheet", action="append")
    p.add_argument("--ref", action="append", help="reference pattern, e.g. U3 or R7*")
    p.add_argument("--pins", action="store_true", help="also list each pin's net")
    p.set_defaults(fn=_parts)
    p = sub.add_parser("deck", help="print the ngspice deck a circuit makes")
    common(p)
    p.add_argument("--circuit", required=True)
    p.add_argument("--analysis")
    p.set_defaults(fn=_deck)
    p = sub.add_parser("guide", help="how to run a study, for a person or an agent")
    p.set_defaults(fn=_guide)
    args = ap.parse_args(argv)
    args.command = f"{PROG} {shlex.join(argv)}"
    try:
        return args.fn(args) or 0
    except (sim.SimError, M.ModelError, RuntimeError, ValueError, KeyError, OSError) as e:
        print(f"{PROG}: {e}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
