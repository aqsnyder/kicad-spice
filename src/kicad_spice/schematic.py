"""What the .kicad_sch files say and an XML netlist does not, or not in every KiCad.

- The parts marked "Exclude from simulation". KiCad 11 writes the mark into the netlist. KiCad 9 and 10 leave it
  out, and a part so marked would be simulated with them and not with KiCad 11.
- The page number of each sheet. A netlist counts the sheets instead, and KiCad 9 not in the order of 10 and 11.
- The parts on each sheet file. kicad-cli leaves out a file that it cannot read, and reports success.
"""
import json
import re
from dataclasses import dataclass, field
from pathlib import Path

_TOKEN = re.compile(r'"((?:[^"\\]|\\.)*)"|([()])|([^\s()"]+)', re.S)
# fields that older KiCads kept the mark in, and the text that sets it: KiCad still reads them as the mark
_OLD_FIELDS = {"Sim.Enable": "0", "Spice_Netlist_Enabled": "N"}


@dataclass
class Sheets:
    excluded: set = field(default_factory=set)    # references of the parts excluded from simulation
    refs: dict = field(default_factory=dict)      # sheet file -> references of the parts on it
    # sheet, as its path of ids in the netlist -> page number. A sheet at the top goes by its name: / or /Name/
    pages: dict = field(default_factory=dict)
    missing: list = field(default_factory=list)   # sheet files that are not there


@dataclass
class _Symbol:
    file: Path
    uuid: str
    marked: bool
    refs: list                                    # what its reference can be, the likeliest first
    unit: str
    lib: str
    power: bool                                   # made from a power symbol of the library
    suffix: str                                   # of the references on its sheet (KiCad 11)


def _parse(path):
    stack = [[]]
    try:
        for text, bracket, word in _TOKEN.findall(path.read_text(encoding="utf-8")):
            if bracket == "(":
                stack.append([])
            elif bracket:
                done = stack.pop()
                stack[-1].append(done)
            else:
                stack[-1].append(word or re.sub(r"\\(.)", r"\1", text))
        return stack[0][0]
    except IndexError:
        raise ValueError(f"{path} is not a KiCad schematic")


def _all(node, name):
    return [n for n in node if isinstance(n, list) and n and n[0] == name]


def _value(node, name):
    return next((n[1] for n in _all(node, name) if len(n) > 1), None)


def expand(text, names):
    """The text with the project's text variables in it."""
    return re.sub(r"\$\{([^{}]+)\}", lambda m: str(names.get(m[1], m[0])), text)


def sheet_file(text, names):
    """The file name of a sheet as a path: KiCad 10 and 11 take text variables in it, and every KiCad a backslash."""
    return expand(text, names).replace("\\", "/")


def project(root):
    """What the project file beside the root schematic says: its text variables, [(file, id, name)] of the sheets at
    the top, and whether references end with the suffix of their sheet (KiCad 11). At the top is the root schematic,
    and since KiCad 10 any others the project lists beside it, which kicad-cli reads with it. The id is empty where it
    is the file's own."""
    root = Path(root)
    names = {"PROJECTNAME": root.stem}
    try:
        pro = json.loads(root.with_suffix(".kicad_pro").read_text(encoding="utf-8"))
        sch = pro.get("schematic") or {}
        listed = [(root.parent / s["filename"], s.get("uuid", "").strip("0-") and s["uuid"], s.get("name", ""))
                  for s in sch.get("top_level_sheets") or []]
        names.update(pro.get("text_variables") or {})
        suffixes = bool((sch.get("annotation") or {}).get("reused_sheet_suffixes"))
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return names, [(root, "", "")], False
    several = len(listed) > 1 and root in [file for file, _, _ in listed]
    return names, listed if several else [(root, "", "")], suffixes


def read(root, known=()):
    """The Sheets of a schematic. A part is excluded by its own mark or by that of a sheet it is on. A sheet used
    twice gives its parts a reference for each use, stored with the path of sheet symbols that leads there. `known`
    are the references in the netlist: they settle it where the files do not say which one KiCad gives a part."""
    root = Path(root)
    names, top, suffixes = project(root)
    out, trees, symbols = Sheets(), {}, []
    old = {}                                      # what KiCad 6 stored in the root file instead of with the item

    def uses(item, path):
        """(the use stored for an item at a path, the ones KiCad takes without it). Without it KiCad 10 and 11 take
        the project's first, and KiCad 9 the first."""
        every = [(project[1], p) for i in _all(item, "instances") for project in _all(i, "project")
                 for p in _all(project, "path")]
        here = [p for _, p in every if p[1] == path][-1:]
        at = "/".join([*path.split("/")[2:], _value(item, "uuid") or ""])
        return (here or [old[at]] if here or at in old else [],
                [p for name, p in every if name == root.stem][:1] + [p for _, p in every][:1])

    def walk(file, path, name, marked, suffix, given, above):
        if file in above or file.is_dir():        # a sheet with no file name gives the folder
            return
        if not file.is_file():
            out.missing.append(file)
            return
        if file not in trees:
            trees[file], out.refs[file] = _parse(file), set()
        tree = trees[file]
        path = path or "/" + (_value(tree, "uuid") or "")
        if not above:
            own = {p[1].strip("/"): p for kind in ("sheet_instances", "symbol_instances") for i in _all(tree, kind)
                   for p in _all(i, "path")}
            out.pages[f"/{name}/" if name else "/"] = _value(own.pop("", []), "page")
            old.update(own)
        power = {s[1]: bool(_all(s, "power")) for libs in _all(tree, "lib_symbols") for s in _all(libs, "symbol")}
        for item in _all(tree, "symbol") + _all(tree, "sheet"):
            fields = {p[1]: p[2] for p in _all(item, "property") if len(p) > 2}
            mark = _value(item, "exclude_from_sim") == "yes"
            for field_name, text in _OLD_FIELDS.items():
                if field_name in fields:
                    mark = fields[field_name] == text
            uuid = _value(item, "uuid") or ""
            here, other = uses(item, path)
            if item[0] == "sheet":
                below = f"{path}/{uuid}"
                out.pages["/" + "/".join(below.split("/")[2:]) + "/"] = _value(here[0], "page") if here else None
                file_name = sheet_file(fields.get("Sheetfile") or fields.get("Sheet file", ""), names)
                fields = {**given, "Reference Suffix": "", **fields}
                walk(file.parent / file_name, below, "", marked or mark,
                     suffix + expand(fields["Reference Suffix"], fields), fields, (*above, file))
                continue
            drawn = fields.get("Reference", "")
            refs = [_value(p, "reference") or drawn for p in here or other] or [drawn]
            if refs[0] and not refs[0].startswith("#"):         # power symbols and flags have it
                symbols.append(_Symbol(file, uuid, marked or mark, refs, _value((here or other or [[]])[0], "unit"),
                                       _value(item, "lib_id"),
                                       power.get(_value(item, "lib_name")) or power.get(_value(item, "lib_id"), False),
                                       suffix))

    for file, uuid, name in top:
        walk(file, uuid and "/" + uuid, name, False, "", {}, ())
    if any(s.suffix for s in symbols):
        _suffixes(symbols, suffixes)
    units = {}
    for s in symbols:
        ref = next((r for r in s.refs if r in known), s.refs[0])
        if s.power and ref not in known:          # no part, whatever its reference: KiCad 9 leaves it out of a netlist
            continue
        out.refs[s.file].add(ref)
        units.setdefault(ref, []).append((s.uuid, s.marked))
    # KiCad takes the marks of a part drawn as several units from the unit with the lowest id
    out.excluded = {ref for ref, found in units.items() if min(found)[1]}
    return out


def _suffixes(symbols, on):
    """In KiCad 11 a sheet can have a suffix for the references of its parts: R1_A. The files store them with it. If
    the project has it switched off, the reference is the part before it. A part that has its units on several sheets
    has the lowest of their suffixes."""
    parts = {}
    for s in symbols:
        base = s.refs[0].removesuffix(s.suffix)
        if on:
            parts.setdefault((base, s.lib), []).append(s)
        else:
            s.refs.append(base)
    for (base, _), some in parts.items():
        one = len({s.unit for s in some}) == len(some)
        for s in some:
            s.refs.insert(0, base + (min(o.suffix for o in some) if one else s.suffix))
