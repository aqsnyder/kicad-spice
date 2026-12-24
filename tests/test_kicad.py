"""The whole flow on a real schematic: kicad-cli's netlist, ngspice, the record and the figure of the sheets.

tests/filter is stored in KiCad 9's format, and the expected results are the same for KiCad 9, 10 and 11. The tests
skip themselves without kicad-cli and ngspice; KICAD_SPICE_REQUIRE_TOOLS=1 makes them fail instead (CI sets it)."""
import json
import os
import re
import shutil
import subprocess
import xml.etree.ElementTree as ET
from pathlib import Path

import pytest

from kicad_spice import cli, sheets, study
from kicad_spice import netlist as N
from kicad_spice import schematic as S

CLI = os.environ.get("KICAD_CLI") or shutil.which("kicad-cli")
REQUIRED = os.environ.get("KICAD_SPICE_REQUIRE_TOOLS")
pytestmark = pytest.mark.skipif(not (CLI and shutil.which("ngspice")) and not REQUIRED,
                                reason="kicad-cli or ngspice not installed")

EXCLUDED = {"C3": "1u", "C4": "1u", "R3": "100"}
PARTS = """\
C3       1u                                          /Stage 1/          excluded from simulation: left out
           pin 1                     /MID
           pin 2                     GND
R2       10k                                         /Stage 2/          built in
           pin 1                     /MID
           pin 2                     /Stage 2/OUT
U1       DUALAMP            XYZ-AMP2                 /                  subckt (XYZ-AMP2)
           pin 1                     /OUT
           pin 2    -                /OUT
           pin 3    +                /Stage 2/OUT
           pin 4    V-               GND
           pin 5    +                GND
           pin 6    -                Net-(U1B--)
           pin 7                     Net-(U1B--)
           pin 8    V+               +5V
"""
DECK = """\
* parts
CC1 n_MID 0 1e-08
CC2 n_Stage_2_OUT 0 1e-08
RR1 n_IN n_MID 10000
RR2 n_MID n_Stage_2_OUT 10000
XU1 n_OUT n_OUT n_Stage_2_OUT 0 0 n_Net_U1B n_Net_U1B n_5V DUALAMP

* sources
V_n_IN n_IN 0 DC 1 AC 1
V_n_5V n_5V 0 DC 5
"""


@pytest.fixture
def sch(tmp_path):
    shutil.copytree(Path(__file__).parent / "filter", tmp_path / "filter")
    return tmp_path / "filter" / "filter.kicad_sch"


def test_parts_and_deck(sch, capsys):
    assert cli.main(["parts", str(sch), "--ref", "U1", "--ref", "R2", "--ref", "C3", "--pins"]) == 0
    assert capsys.readouterr().out == PARTS
    assert cli.main(["deck", str(sch), "--circuit", "filter", "--analysis", "Response"]) == 0
    assert DECK in capsys.readouterr().out


def test_marks_are_those_kicad_11_writes(sch, tmp_path):
    release = N.export_xml(sch, tmp_path / "net.xml")
    written = {c.get("ref") for c in ET.parse(tmp_path / "net.xml").getroot().iter("comp")
               if any(p.get("name") == "exclude_from_sim" for p in c.findall("property"))}
    assert S.read(sch).excluded == set(EXCLUDED)
    assert written == (set(EXCLUDED) if int(release.split(".")[0]) >= 11 else set())


def test_run_and_status(sch, capsys):
    before = study.schematic_hash(sch)
    assert cli.main(["status", str(sch)]) == 1 and "NO RECORD" in capsys.readouterr().out
    assert cli.main(["run", str(sch)]) == 0
    rec = sch.with_suffix(".spice") / "two-stage-filter"
    s = json.loads((rec / "summary.json").read_text())
    assert s["parts"] == ["C1", "C2", "R1", "R2", "U1"] and s["models"] == {"U1": "XYZ-AMP2"}
    assert s["left_out"] == dict.fromkeys(EXCLUDED, "excluded from simulation") and s["boundary"] == []
    bias, sweep = s["analyses"]
    assert bias["voltages"]["U1.1"] == pytest.approx(1, abs=1e-3)
    # two equal RC stages, one loading the other: 3 dB down at 0.3742 / (2 pi RC)
    f_high, gain = (c["value"] for c in sweep["checks"])
    assert f_high == pytest.approx(595.6, rel=0.005) and gain == pytest.approx(-32.63, abs=0.02)
    text = (rec / "report.md").read_text()
    assert "| Left out | " + ", ".join(f"{r} (excluded from simulation)" for r in EXCLUDED) + " |" in text
    for ref, value in EXCLUDED.items():
        assert f"| {ref} | {value} | – | – | excluded from simulation |" in text
    assert f"kicad-cli {s['netlist_tool']}" in text and re.match(r"\d+\.\d", s["netlist_tool"])
    # the run changes no file of the schematic, so its record is current
    assert study.schematic_hash(sch) == before == s["schematic"]["sha256"]
    assert sorted(s["schematic"]["files"]) == ["filter.kicad_sch", "load.kicad_sch", "stage.kicad_sch"]
    capsys.readouterr()
    assert cli.main(["status", str(sch)]) == 0 and "| ok | current |" in capsys.readouterr().out


def test_figure_of_the_sheets(sch):
    if not REQUIRED:
        pytest.importorskip("pypdfium2")
    nl = N.load(sch)
    assert nl.sheets == {"/": "1", "/Stage 1/": "2", "/Stage 2/": "3", "/Load/": "4"}
    nums = sheets.pages(nl, ["/"], ["R1", "R2", "U1"])
    images = sheets.render(sch, nums)
    assert [n for n, _ in images] == ["1", "2", "3"]
    (_, top), (_, one), (_, two) = images
    # one sheet used twice: the same drawing but for the references. The sizes are those of the drawings, in 1/170 inch
    assert one.shape == two.shape and (one != two).any()
    assert top.shape[1] > 1.2 * one.shape[1] and one.min() < 100
    assert not list(sch.parent.glob("tmp*"))
    # the figure is drawn by the page numbers of the schematic, which need not count the sheets
    text = sch.read_text(encoding="utf-8")
    assert text.count('(page "2")') == 1
    sch.write_text(text.replace('(page "2")', '(page "7")'), encoding="utf-8")
    nl = N.load(sch)
    assert nl.sheets == {"/": "1", "/Stage 1/": "7", "/Stage 2/": "3", "/Load/": "4"}
    (page, again), = sheets.render(sch, sheets.pages(nl, [], ["R1"]))
    assert page == "7" and (again == one).all()


def test_figure_of_sheets_with_other_page_numbers(sch):
    if not REQUIRED:
        pytest.importorskip("pypdfium2")
    one, two = (img for _, img in sheets.render(sch, ["2", "3"]))
    text = sch.read_text(encoding="utf-8")
    sch.write_text(text.replace('(page "2")', '(page "B")').replace('(page "3")', '(page "12")'), encoding="utf-8")
    nl = N.load(sch)
    nums = sheets.pages(nl, [], ["R1", "R2", "U1"])
    assert nums == ["1", "12", "B"] and nl.sheets["/Stage 1/"] == "B"
    images = dict(sheets.render(sch, nums))
    assert (images["B"] == one).all() and (images["12"] == two).all()


def test_sheet_saved_by_a_newer_kicad(sch):
    # one unit of U1 is on that sheet and the others are not
    stage = sch.with_name("stage.kicad_sch")
    text, n = re.subn(r"\(version \d+\)", "(version 20991231)", stage.read_text(encoding="utf-8"), count=1)
    assert n == 1 and '(reference "C4")' in text
    stage.write_text(text.replace('(reference "C4")', '(reference "U1")'), encoding="utf-8")
    with pytest.raises(RuntimeError, match=r"left out parts of .*: C1, C2, C3, R1, R2 of stage\.kicad_sch\. A newer"):
        N.load(sch)


def test_second_sheet_at_the_top(sch):
    if not REQUIRED:
        pytest.importorskip("pypdfium2")
    (_, load), = sheets.render(sch, ["4"])
    root, below = re.search(r'\(path "/([^/"]+)/([^"]+)"', sch.with_name("load.kicad_sch").read_text()).groups()
    second = sch.with_name("load.kicad_sch").read_text().replace(f"/{root}/{below}", "/id2").rstrip()[:-1]
    sch.with_name("second.kicad_sch").write_text(second.replace('(reference "R3")', '(reference "R9")')
                                                + '(sheet_instances (path "/" (page "S7"))))')
    tops = [{"filename": sch.name, "uuid": root, "name": "Main"},
            {"filename": "second.kicad_sch", "uuid": "id2", "name": "Second"}]
    sch.with_suffix(".kicad_pro").write_text(json.dumps({"schematic": {"top_level_sheets": tops}}))
    if int(N._kicad_cli(["version"], sch.parent).stdout.split(".")[0]) < 10:
        with pytest.raises(RuntimeError, match=r": R9 of second\.kicad_sch\. A newer"):
            N.load(sch)                     # KiCad 9 reads the first one only
        return
    nl = N.load(sch)
    assert nl.parts["R9"].sheet == "/Second/" and nl.sheets["/Second/"] == "S7" and nl.sheets["/Main/"] == "1"
    (_, image), = sheets.render(sch, sheets.pages(nl, [], ["R9"]))
    assert image.shape == load.shape


def test_schematic_saved_in_the_format_of_this_kicad(sch, capsys):
    """KiCad 10 and 11 write other files for the same schematic: the record is out of date, the results stay."""
    assert cli.main(["run", str(sch)]) == 0
    version = N._kicad_cli(["version"], sch.parent).stdout
    if int(version.split(".")[0]) < 10:
        return                              # the files are KiCad 9's own
    for f in sch.parent.glob("*.kicad_sch"):
        subprocess.run([CLI, "sch", "upgrade", "--force", str(f)], check=True, stdout=subprocess.DEVNULL)
    capsys.readouterr()
    assert cli.main(["status", str(sch)]) == 1
    assert "STALE: the schematic has changed |" in capsys.readouterr().out
    assert cli.main(["run", str(sch), "--no-record"]) == 0
    assert "nothing moved since the record" in capsys.readouterr().out
    assert S.read(sch).excluded == set(EXCLUDED)
    assert cli.main(["deck", str(sch), "--circuit", "filter"]) == 0
    assert DECK in capsys.readouterr().out
