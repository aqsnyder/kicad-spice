"""The schematic's netlist: which pin of which part is on which net.

Read from KiCad's XML netlist (`kicad-cli sch export netlist --format kicadxml`), which keeps what a
SPICE netlist drops: the sheet each part is on, every field, and pin names. A schematic given directly is
exported first with kicad-cli: on the PATH, or in the Docker image named by KICAD_SPICE_IMAGE.
"""
import os
import shutil
import subprocess
import tempfile
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from fnmatch import fnmatchcase
from pathlib import Path


@dataclass
class Part:
    ref: str
    value: str
    lib: str                    # library symbol name
    sheet: str                  # sheet path by name, e.g. /Power/
    fields: dict = field(default_factory=dict)
    pins: dict = field(default_factory=dict)      # pin number -> net name
    pin_names: dict = field(default_factory=dict)  # pin number -> pin name

    @property
    def mpn(self):
        for k in ("MPN", "Manufacturer Part Number", "Mfr. Part #", "Part Number", "PN"):
            if self.fields.get(k):
                return self.fields[k]
        return None

    @property
    def prefix(self):
        return "".join(ch for ch in self.ref if ch.isalpha())

    def excluded_from_sim(self):
        return (str(self.fields.get("Sim.Enable", "")).strip() in ("0", "false", "False")
                or "exclude_from_sim" in self.fields)

    @property
    def dnp(self):
        """Marked Do Not Populate in the schematic."""
        return "dnp" in self.fields


@dataclass
class Netlist:
    path: Path
    source: str                 # the schematic or netlist file the parts came from
    parts: dict                 # ref -> Part
    nets: dict                  # net name -> [(ref, pin)]
    tool: str = ""
    sheets: dict = field(default_factory=dict)     # sheet path by name -> page number

    def select(self, sheets=(), refs=(), exclude=()):
        """Refs of the parts a circuit is made of: those on any of `sheets` (a sheet path by name, e.g.
        /Amp/, and every sheet below it) or matching any pattern in `refs`, less those matching `exclude`."""
        out = []
        for ref, p in self.parts.items():
            on = any(p.sheet.startswith(s if s.endswith("/") else s + "/") or p.sheet == s for s in sheets)
            on = on or any(fnmatchcase(ref, pat) for pat in refs)
            if on and not any(fnmatchcase(ref, pat) for pat in exclude):
                out.append(ref)
        return sorted(out, key=_refkey)

    def pin_net(self, spec):
        """'U3.7' -> the net on pin 7 of U3; any other text is taken as a net name."""
        if "." in spec:
            ref, pin = spec.rsplit(".", 1)
            if ref in self.parts and pin in self.parts[ref].pins:
                return self.parts[ref].pins[pin]
        if spec in self.nets:
            return spec
        raise KeyError(f"{spec!r} is neither a net nor a REF.PIN of the schematic")


def _refkey(ref):
    head = "".join(ch for ch in ref if not ch.isdigit())
    num = "".join(ch for ch in ref if ch.isdigit())
    return head, int(num or 0)


def _kicad_cli(args, cwd):
    exe = os.environ.get("KICAD_CLI") or shutil.which("kicad-cli")
    if exe:
        return subprocess.run([exe, *args], cwd=cwd, capture_output=True, text=True, timeout=600)
    image = os.environ.get("KICAD_SPICE_IMAGE")
    if not image:
        raise RuntimeError("kicad-cli is not on the PATH: set KICAD_CLI, or KICAD_SPICE_IMAGE to a KiCad Docker "
                           "image, or give the XML netlist instead of the schematic")
    return subprocess.run(["docker", "run", "--rm", "-u", f"{os.getuid()}:{os.getgid()}", "-v", f"{cwd}:/w",
                           "-w", "/w", "-e", "HOME=/tmp", image, "kicad-cli", *args],
                          capture_output=True, text=True, timeout=900)


def export_xml(schematic, out_xml):
    """Export a schematic's XML netlist with kicad-cli. Returns the kicad-cli version text."""
    sch = Path(schematic).resolve()
    out_xml = Path(out_xml).resolve()
    with tempfile.TemporaryDirectory(dir=sch.parent) as tmp:
        rel = Path(tmp).name + "/net.xml"
        r = _kicad_cli(["sch", "export", "netlist", "--format", "kicadxml", "-o", rel, sch.name], sch.parent)
        made = sch.parent / rel
        if r.returncode != 0 or not made.exists():
            raise RuntimeError(f"kicad-cli could not export the netlist:\n{r.stdout}\n{r.stderr}")
        shutil.move(str(made), out_xml)
    v = _kicad_cli(["version"], sch.parent)
    return v.stdout.strip()


def load(path, cache=None):
    """A Netlist from a .kicad_sch (exported first) or a KiCad XML netlist."""
    path = Path(path)
    tool = ""
    if path.suffix == ".kicad_sch":
        xml = Path(cache) if cache else Path(tempfile.mkstemp(suffix=".xml")[1])
        tool = export_xml(path, xml)
    else:
        xml = path
    root = ET.parse(xml).getroot()
    parts = {}
    for c in root.find("components"):
        ref = c.get("ref")
        lib = c.find("libsource")
        fields = {f.get("name"): (f.text or "") for f in c.iter("field")}
        for prop in c.findall("property"):
            fields.setdefault(prop.get("name"), prop.get("value") or "")
        sp = c.find("sheetpath")
        parts[ref] = Part(ref=ref, value=c.findtext("value") or "", lib=lib.get("part") if lib is not None else "",
                          sheet=sp.get("names") if sp is not None else "/", fields=fields)
    nets = {}
    for n in root.find("nets"):
        name = n.get("name")
        nodes = []
        for x in n.findall("node"):
            ref, pin = x.get("ref"), x.get("pin")
            nodes.append((ref, pin))
            if ref in parts:
                parts[ref].pins[pin] = name
                if x.get("pinfunction"):
                    parts[ref].pin_names[pin] = x.get("pinfunction")
        nets[name] = nodes
    design = root.find("design")
    sheets = {s.get("name"): s.get("number") for s in (design.findall("sheet") if design is not None else [])}
    return Netlist(path=xml, source=str(path), parts=parts, nets=nets, tool=tool, sheets=sheets)
