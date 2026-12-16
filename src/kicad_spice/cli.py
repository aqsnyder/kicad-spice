"""kicad-spice command line."""
import argparse
import shlex
import sys
from pathlib import Path

from . import __version__
from . import netlist as N
from . import sim, study


def _parts(args):
    nl = N.load(args.netlist or args.schematic)
    lib = None
    side = Path(args.sidecar) if args.sidecar else Path(args.schematic).with_suffix(".spice.toml")
    if side.exists():
        _, lib = study.load_sidecar(side)
    refs = nl.select(args.sheet or (), args.ref or ())
    for r in refs:
        p = nl.parts[r]
        m = lib.find(p) if lib else None
        how = (f"{m.kind} ({m.key})" if m else
               ("built in" if p.prefix in ("R", "C", "L") and __import__("kicad_spice.values", fromlist=["parse"]).parse(p.value) is not None
                else "NO MODEL"))
        print(f"{r:8} {p.value:18} {p.mpn or '':24} {p.sheet:18} {how}")
        if args.pins:
            for pin, net in sorted(p.pins.items(), key=lambda x: (len(x[0]), x[0])):
                print(f"           pin {pin:4} {p.pin_names.get(pin, ''):16} {net}")


def _deck(args):
    side = Path(args.sidecar) if args.sidecar else Path(args.schematic).with_suffix(".spice.toml")
    cfg, lib = study.load_sidecar(side)
    nl = N.load(args.netlist or args.schematic)
    for c in cfg.get("circuit", []):
        if args.circuit.lower() in c.get("name", "").lower():
            a = next((x for x in c.get("analysis", []) if args.analysis and args.analysis.lower() in x.get("name", "").lower()), None)
            print(sim.build(nl, lib, c, a, base=side.parent).text.replace("{out}", "run"))
            return
    raise SystemExit(f"no circuit matches {args.circuit!r}")


def _run(args):
    base, done = study.run(args.schematic, args.sidecar, args.out, args.circuit, args.netlist,
                           command="kicad-spice " + shlex.join(sys.argv[1:]))
    bad = 0
    for c, s in done:
        n = sum(1 for a in s["analyses"] for ch in a.get("checks", []) if ch["passed"] is False)
        n += sum(1 for a in s["analyses"] if "error" in a)
        bad += n
        print(f"{'✓' if not n else '✗'} {c.get('name')}: {base / study.slug(c.get('name', 'circuit'))}/report.html")
        for a in s["analyses"]:
            if "error" in a:
                print(f"    {a['name']}: ngspice did not finish")
            for ch in a.get("checks", []):
                mark = {True: "✓", False: "✗", None: " "}[ch["passed"]]
                print(f"    {mark} {a['name']}: {study._check_text(ch)} = {study.fmt(ch['value'], ch['measure'])}")
    return 1 if bad else 0


def main(argv=None):
    ap = argparse.ArgumentParser(prog="kicad-spice", description=__doc__)
    ap.add_argument("--version", action="version", version=f"kicad-spice {__version__}")
    sub = ap.add_subparsers(dest="cmd", required=True)

    def common(p):
        p.add_argument("schematic", help="the project's root .kicad_sch")
        p.add_argument("--sidecar", help="default: <schematic>.spice.toml")
        p.add_argument("--netlist", help="a KiCad XML netlist to read instead of exporting one with kicad-cli")

    p = sub.add_parser("run", help="run the sidecar's circuits and write a study record for each")
    common(p)
    p.add_argument("--circuit", help="only circuits whose name contains this text")
    p.add_argument("--out", help="where records go (default: <schematic>.spice/ beside it)")
    p.set_defaults(fn=_run)
    p = sub.add_parser("parts", help="list parts by sheet or reference and the model each would take")
    common(p)
    p.add_argument("--sheet", action="append")
    p.add_argument("--ref", action="append", help="reference pattern, e.g. U13 or R7*")
    p.add_argument("--pins", action="store_true", help="also list each pin's net")
    p.set_defaults(fn=_parts)
    p = sub.add_parser("deck", help="print the ngspice deck a circuit makes")
    common(p)
    p.add_argument("--circuit", required=True)
    p.add_argument("--analysis")
    p.set_defaults(fn=_deck)
    args = ap.parse_args(argv)
    try:
        return args.fn(args) or 0
    except (sim.SimError, N.__dict__.get("RuntimeError", RuntimeError), ValueError, KeyError) as e:
        print(f"kicad-spice: {e}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
