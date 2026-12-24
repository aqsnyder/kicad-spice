"""What is read from the .kicad_sch files: the marks "Exclude from simulation" and page numbers. No KiCad needed."""
import json
from pathlib import Path

import pytest

from kicad_spice import netlist as N
from kicad_spice import schematic as S
from kicad_spice import cli, sheets, sim, study

from netlists import xml

FILTER = Path(__file__).parent / "filter"           # two uses of one sheet, and a sheet that is excluded as a whole
EXCLUDED = {"C3", "C4", "R3"}


def filter_xml(tmp_path, tool, parts=("C1", "C2", "C3", "C4", "R1", "R2", "R3", "U1")):
    """A netlist of the filter as KiCad 9 or 10 writes it: without the marks."""
    out = tmp_path / "filter.xml"
    name = "Pin_1" if "Eeschema 9" in tool else "Pin_1_1"
    out.write_text(xml([(r, "10k" if r[0] == "R" else "1u", r[0], "/", {}) for r in parts],
                       {"A": [(r, "1", name) for r in parts], "GND": [(r, "2", None) for r in parts]}, tool=tool))
    return out


def symbol(ref, uuid="a1", mark="no", fields="", uses=""):
    return (f'(symbol (lib_id "Device:R") (exclude_from_sim {mark}) (uuid "{uuid}") '
            f'(property "Reference" "{ref}" (at 0 0 0)) {fields} (instances {uses}))')


def use(ref, path, project="top"):
    return f'(project "{project}" (path "{path}" (reference "{ref}") (unit 1)))'


def sheet(file, uuid, mark="no", page="", above="/root", fields=""):
    return (f'(sheet (exclude_from_sim {mark}) (uuid "{uuid}") (property "Sheetname" "S") '
            f'(property "Sheetfile" "{file}") {fields} (instances (project "top" (path "{above}" (page "{page}")))))')


def write(path, *items, uuid="root"):
    lib = '(lib_symbols (symbol "Device:R" (exclude_from_sim yes) (property "Reference" "R")))'
    text = '(text "a (bracket \\" in a text" (exclude_from_sim yes))'
    path.write_text(f'(kicad_sch (version 20250114) (uuid "{uuid}") {lib} {text} {" ".join(items)})')
    return path


def test_marks_of_parts_and_sheets():
    found = S.read(FILTER / "filter.kicad_sch")
    assert found.excluded == EXCLUDED
    assert {f.name: r for f, r in found.refs.items()} == {"filter.kicad_sch": {"U1"}, "load.kicad_sch": {"R3"},
                                                    "stage.kicad_sch": {"R1", "R2", "C1", "C2", "C3", "C4"}}


def test_reference_of_each_use_of_a_sheet(tmp_path):
    # another project uses the sheet too, and a sheet below an excluded one is excluded with it
    uses = use("R9", "/other/t", "other") + use("R1", "/root/s1/t") + use("R2", "/root/s2/t")
    write(tmp_path / "low.kicad_sch", symbol("R1", uses=uses))
    write(tmp_path / "mid.kicad_sch", sheet("low.kicad_sch", "t"))
    top = write(tmp_path / "top.kicad_sch", sheet("mid.kicad_sch", "s1"), sheet("mid.kicad_sch", "s2", "yes"),
                symbol("R5", mark="yes"), symbol("#PWR01", mark="yes"))
    found = S.read(top)
    assert found.excluded == {"R2", "R5"} and found.refs[tmp_path / "low.kicad_sch"] == {"R1", "R2"}


def test_part_without_a_reference_for_its_place(tmp_path):
    # KiCad 10 and 11 give it the project's first one, KiCad 9 the first: the netlist says which it was
    uses = use("R77", "/x", "other") + use("R78", "/old")
    top = write(tmp_path / "top.kicad_sch", symbol("R1", mark="yes", uses=uses))
    assert S.read(top).excluded == S.read(top, {"R78"}).excluded == {"R78"}
    assert S.read(top, {"R77", "R1"}).excluded == {"R77"}
    write(top, symbol("R1", uses=use("R2", "/root", "before") + use("R3", "/root") + use("R4", "/old")))
    assert S.read(top, {"R2", "R4"}).refs == {top: {"R3"}}          # of two for the place KiCad takes the last


def test_reference_suffixes(tmp_path):
    # KiCad 11: a part on a sheet with the suffix _B is R1_B in the netlist. One with units on several sheets has the
    # lowest suffix of them, and without the project's setting there are none
    def suffix(text):
        return f'(property "Reference Suffix" "{text}") (property "CH" "7")'
    low = write(tmp_path / "low.kicad_sch", symbol("R1", uses=use("R1", "/root/a") + use("R1_A7", "/root/b")),
                symbol("U1", "a2", uses=use("U1", "/root/a") + use("U1", "/root/b").replace("unit 1", "unit 2")))
    top = write(tmp_path / "top.kicad_sch", symbol("C1"), sheet("low.kicad_sch", "a", fields=suffix("_B")),
                sheet("low.kicad_sch", "b", fields=suffix("_A${CH}")))
    assert S.read(top, {"C1", "R1", "U1"}).refs == {top: {"C1"}, low: {"R1", "U1"}}
    (tmp_path / "top.kicad_pro").write_text('{"schematic": {"annotation": {"reused_sheet_suffixes": true}}}')
    assert S.read(top).refs == {top: {"C1"}, low: {"R1_B", "R1_A7", "U1_A7"}}


def test_sheet_files_named_with_a_variable_and_as_in_kicad_6(tmp_path):
    (tmp_path / "top.kicad_pro").write_text('{"text_variables": {"DIR": "sub"}}')
    (tmp_path / "sub").mkdir()
    low = write(tmp_path / "sub" / "low.kicad_sch", symbol("R", "r"))
    top = write(tmp_path / "top.kicad_sch", sheet("${DIR}/low.kicad_sch", "a").replace("Sheetfile", "Sheet file"),
                '(sheet_instances (path "/" (page "1")) (path "/a" (page "5")))'
                '(symbol_instances (path "/a/r" (reference "R1") (unit 1)))')
    found = S.read(top)
    assert found.refs == {top: set(), low: {"R1"}} and study.schematic_files(top) == [top, low]
    write(top, *([sheet("sub/low.kicad_sch", "a").split("(instances")[0] + ")"]),
          '(sheet_instances (path "/" (page "1")) (path "/a" (page "5")))')
    assert S.read(top).pages == {"/": "1", "/a/": "5"}


def test_other_names_of_sheet_files(tmp_path):
    (tmp_path / "sub").mkdir()
    low = write(tmp_path / "sub" / "low.kicad_sch", symbol("R1"))
    named = write(tmp_path / "top_b.kicad_sch", symbol("R2"))
    top = write(tmp_path / "top.kicad_sch", sheet(r"sub\\low.kicad_sch", "a"), sheet("${PROJECTNAME}_b.kicad_sch", "b"))
    found = S.read(top)
    assert found.refs == {top: set(), low: {"R1"}, named: {"R2"}} and not found.missing
    assert study.schematic_files(top) == [top, low, named]


def test_power_symbols_are_no_parts(tmp_path):
    # KiCad 9 leaves one out of the netlist whatever its reference, 10 and 11 only if it starts with a #
    top = write(tmp_path / "top.kicad_sch", symbol("PWR1", mark="yes"), symbol("#PWR02"))
    top.write_text(top.read_text().replace('(symbol "Device:R"', '(symbol "Device:R" (power)'))
    assert S.read(top).refs == {top: set()} and not S.read(top).excluded
    assert S.read(top, {"PWR1"}).refs == {top: {"PWR1"}}


def test_part_of_several_units(tmp_path):
    # KiCad takes the marks of a part from its unit with the lowest id
    top = write(tmp_path / "top.kicad_sch", symbol("U1", "b"), symbol("U1", "a", "yes"),
                symbol("U2", "b", "yes"), symbol("U2", "a"))
    assert S.read(top).excluded == {"U1"}


def test_marks_of_older_kicads(tmp_path):
    top = write(tmp_path / "top.kicad_sch", symbol("R1", fields='(property "Sim.Enable" "0")'),
                symbol("R2", mark="yes", fields='(property "Sim.Enable" "1")'),
                symbol("R3", fields='(property "Spice_Netlist_Enabled" "N")'))
    assert S.read(top).excluded == {"R1", "R3"}


def test_page_numbers(tmp_path):
    # a netlist counts the sheets from 1; kicad-cli plots them by the page number the schematic gives them
    write(tmp_path / "low.kicad_sch", symbol("R1"))
    write(tmp_path / "mid.kicad_sch", sheet("low.kicad_sch", "t", page="A7", above="/root/s"))
    top = write(tmp_path / "top.kicad_sch", sheet("mid.kicad_sch", "s", page="12"),
                '(sheet_instances (path "/" (page "3")))')
    assert S.read(top).pages == {"/": "3", "/s/": "12", "/s/t/": "A7"}
    net = tmp_path / "top.xml"
    net.write_text(xml([("R1", "1k", "R", "/Mid/Low/", {})], {}, {"/": "1", "/Mid/": "2", "/Mid/Low/": "3"})
                   .replace('name="/Mid/" tstamps="/"', 'name="/Mid/" tstamps="/s/"')
                   .replace('name="/Mid/Low/" tstamps="/"', 'name="/Mid/Low/" tstamps="/s/t/"'))
    assert N.load(net).sheets == {"/": "1", "/Mid/": "2", "/Mid/Low/": "3"}
    nl = N.load(net, schematic=top)
    assert nl.sheets == {"/": "3", "/Mid/": "12", "/Mid/Low/": "A7"}
    assert sheets.pages(nl, nl.sheets, []) == ["3", "12", "A7"]


def test_sheets_that_have_no_page_number_of_their_own(tmp_path):
    # kicad-cli plots a sheet by its page number: without one, or with that of another, it could be the wrong sheet
    net = tmp_path / "top.xml"
    net.write_text(xml([("R1", "1k", "R", "/A/", {})], {}, {"/": "1", "/A/": "2", "/B/": "3"})
                   .replace('name="/A/" tstamps="/"', 'name="/A/" tstamps="/a/"')
                   .replace('name="/B/" tstamps="/"', 'name="/B/" tstamps="/b/"'))
    low = write(tmp_path / "low.kicad_sch", symbol("R1"))
    for page, said in (("2", "the sheet /A/ shares its page number 2 with another sheet"),
                       ("", "the sheet /A/ has no page number")):
        top = write(tmp_path / "top.kicad_sch", sheet(low.name, "a", page=page), sheet(low.name, "b", page="2"),
                    '(sheet_instances (path "/" (page "1")))')
        nl = N.load(net, schematic=top)
        with pytest.raises(sheets.NoSheet, match=said):
            sheets.pages(nl, [], ["R1"])
        assert sheets.pages(nl, ["/"], []) == ["1"]
    net.write_text(xml([("R1", "1k", "R", "/", {})], {}, {"/": "1"}))
    assert sheets.pages(N.load(net, schematic=low), [], ["R1"]) == [""]         # a schematic of one sheet needs none


def test_not_a_schematic(tmp_path):
    bad = tmp_path / "top.kicad_sch"
    for text in ("", "(kicad_sch))", "(kicad_sch"):
        bad.write_text(text)
        with pytest.raises(ValueError, match="not a KiCad schematic"):
            S.read(bad)


def test_other_top_sheets_of_the_project(tmp_path):
    # since KiCad 10 a project can have several sheets at the top; kicad-cli reads them all with the root
    top = write(tmp_path / "top.kicad_sch", symbol("R1"))
    write(tmp_path / "second.kicad_sch", symbol("R?", mark="yes", uses=use("R2", "/id2")),
          '(sheet_instances (path "/" (page "S7")))', uuid="own")
    assert [f.name for f in study.schematic_files(top)] == ["top.kicad_sch"]
    before = study.schematic_hash(top)
    pro = {"schematic": {"top_level_sheets": [{"filename": "top.kicad_sch", "name": "Root", "uuid": "root"}]}}
    (tmp_path / "top.kicad_pro").write_text(json.dumps(pro))
    assert study.schematic_hash(top) == before
    pro["schematic"]["top_level_sheets"].append({"filename": "second.kicad_sch", "name": "Second", "uuid": "id2"})
    (tmp_path / "top.kicad_pro").write_text(json.dumps(pro))
    assert [f.name for f in study.schematic_files(top)] == ["top.kicad_sch", "second.kicad_sch"]
    assert S.read(top).excluded == {"R2"} and S.read(top).pages == {"/Root/": None, "/Second/": "S7"}
    both = study.schematic_hash(top)
    write(tmp_path / "second.kicad_sch", symbol("R3"), uuid="own")
    assert before != both != study.schematic_hash(top)


@pytest.mark.parametrize("tool", ["Eeschema 9.0.9", "Eeschema 10.0.9"])
def test_netlist_without_the_marks(tmp_path, tool):
    net = filter_xml(tmp_path, tool)
    alone, beside = N.load(net), N.load(net, schematic=FILTER / "filter.kicad_sch")
    assert not any(p.excluded_from_sim() for p in alone.parts.values())
    assert {r for r, p in beside.parts.items() if p.excluded_from_sim()} == EXCLUDED
    d = sim.build(beside, study.M.Library(), {"name": "x", "sheets": ["/"], "exclude": ["U1"]})
    assert d.left_out == dict.fromkeys(sorted(EXCLUDED), "excluded from simulation") and "C3" not in d.text
    assert beside.parts["R1"].pin_names == {"1": "Pin_1"}           # the same name whichever KiCad wrote it


def test_parts_says_excluded(tmp_path, capsys):
    net = filter_xml(tmp_path, "Eeschema 9.0.9")
    assert cli.main(["parts", str(FILTER / "filter.kicad_sch"), "--netlist", str(net), "--ref", "C[13]"]) == 0
    one, three = capsys.readouterr().out.splitlines()
    assert one.endswith("built in") and three.endswith("excluded from simulation: left out")


def test_sheet_that_kicad_cannot_read(tmp_path, monkeypatch):
    # kicad-cli leaves out a sheet file of a newer KiCad and reports success. U1 is on both sheets, and in another
    # project C1 is a U1 too
    top = write(tmp_path / "top.kicad_sch", symbol("U1"), sheet("low.kicad_sch", "a"))
    low = write(tmp_path / "low.kicad_sch", symbol("U1"), symbol("R1", uses=use("R1", "/root/a")), symbol("#PWR01"),
                symbol("C1", uses=use("U1", "/x", "other") + use("C1", "/root/a")))
    written = []
    monkeypatch.setattr(N, "export_xml", lambda sch, out: Path(out).write_text(
        filter_xml(tmp_path, "Eeschema 9.0.9", written).read_text()) and "9.0.9")
    written[:] = "C1", "R1", "U1"
    assert set(N.load(top).parts) == {"C1", "R1", "U1"}
    written[:] = ["U1"]
    with pytest.raises(RuntimeError, match=r"^kicad-cli 9\.0\.9 left out parts of .*top\.kicad_sch: C1, R1 of "
                                           r"low\.kicad_sch\. A newer KiCad is needed, or the file is damaged$"):
        N.load(top)
    low.unlink()
    with pytest.raises(RuntimeError, match=r"^a sheet file of .*top\.kicad_sch is missing: .*low\.kicad_sch$"):
        N.load(top)
    assert set(N.load(tmp_path / "filter.xml", schematic=top).parts) == {"U1"}    # a netlist that was given is whole
