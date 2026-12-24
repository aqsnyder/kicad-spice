import json
import math
import os
import shutil

import pytest

from kicad_spice import models as M
from kicad_spice import netlist as N
from kicad_spice import sim, study
from kicad_spice.values import parse

from netlists import AMP_MODELS, amplifier

needs_ngspice = pytest.mark.skipif(not shutil.which("ngspice") and not os.environ.get("KICAD_SPICE_REQUIRE_TOOLS"),
                                   reason="ngspice not installed")


@pytest.mark.parametrize("text,value", [
    ("4u7", 4.7e-6), ("1k5", 1500), ("9M09", 9.09e6), ("0R", 0), ("0R1", 0.1), ("1u0", 1e-6), ("2.8Meg", 2.8e6),
    ("470nF", 470e-9), ("10 kOhm", 1e4), ("100", 100), ("33p", 33e-12), ("470n 50V", 470e-9), ("15n9", 15.9e-9),
    ("10m", 10e-3), ("1.5", 1.5), ("4.7e-09", 4.7e-9), ("1E3", 1000)])
def test_values(text, value):
    assert parse(text) == pytest.approx(value)


@pytest.mark.parametrize("text", ["DNP", "BLM18AG102", "", None, "1.5k2", "TP"])
def test_not_values(text):
    assert parse(text) is None


def _setup(tmp_path, circuit_extra="", analyses=""):
    xml = amplifier(tmp_path)
    side = tmp_path / "amp.spice.toml"
    side.write_text(AMP_MODELS + f"""
[[circuit]]
name = "Amp chain"
sheets = ["/Amp/"]
exclude = ["TP*"]
sources = {{ "+5V" = 5.0, "/Amp/IN" = "DC 0.1 AC 1 SIN(0.1 10m 100)" }}
{circuit_extra}
{analyses}
""")
    cfg, lib = study.load_sidecar(side)
    return N.load(xml), lib, cfg["circuit"][0], side, xml


def test_select_by_sheet_includes_subsheets(tmp_path):
    nl = N.load(amplifier(tmp_path))
    refs = nl.select(["/Amp/"], exclude=["TP*"])
    assert "R6" in refs and "U2" not in refs and "TP1" not in refs
    assert nl.select(["/Amp/Bias"]) == ["R6", "R7"]
    assert nl.select(refs=["R[12]"]) == ["R1", "R2"]
    assert nl.pin_net("U1.7") == "OUT2" and nl.pin_net("OUT2") == "OUT2"
    with pytest.raises(KeyError):
        nl.pin_net("U1.99")


def test_deck(tmp_path):
    nl, lib, c, _, _ = _setup(tmp_path)
    d = sim.build(nl, lib, c)
    assert "XU1A n_Net_R1_Pad2 n_Net_U1A_IN n_5V 0 n_Amp_OUT1 KS_OPAMP" in d.text
    assert "XU1B n_Amp_OUT1 n_Net_U1B_IN n_5V 0 n_OUT2 KS_OPAMP" in d.text
    assert "CC1 n_Net_R1_Pad2 0 1.59e-08" in d.text
    assert "V_n_Amp_IN n_Amp_IN 0 DC 0.1 AC 1" in d.text and "V_n_5V n_5V 0 DC 5" in d.text
    assert d.boundary == [] and d.left_out == {}
    assert ".subckt KS_OPAMP" in d.text


def test_unknown_part_is_left_out_and_shared_nets_reported(tmp_path):
    nl, lib, c, _, _ = _setup(tmp_path)
    c = {**c, "sheets": ["/Amp/", "/Power/"], "sources": {"/Amp/IN": 0}}
    d = sim.build(nl, lib, c)
    assert d.left_out == {"U2": "no model"}
    c2 = {**c, "sheets": ["/Amp/Bias/"], "sources": {}}
    assert sim.build(nl, lib, c2).boundary == ["+5V"]


def test_model_pin_the_symbol_lacks(tmp_path):
    nl, lib, c, _, _ = _setup(tmp_path)
    lib.add_table({"XYZ-AMP2": {"kind": "opamp", "pins": [3, 2, 8, 4, 9]}}, "test", tmp_path)
    with pytest.raises(M.ModelError, match="pin 9"):
        sim.build(nl, lib, c)


def test_subckt_from_file(tmp_path):
    nl, lib, c, _, _ = _setup(tmp_path)
    (tmp_path / "ldo.lib").write_text(".subckt MYLDO in gnd out\nV1 out gnd 3.3\n.ends MYLDO\n")
    lib.add_table({"XYZ-LDO": {"kind": "subckt", "file": "ldo.lib", "pins": [1, 2, 3]}}, "test", tmp_path)
    c = {**c, "sheets": ["/Power/"], "sources": {"VIN": 5}}
    d = sim.build(nl, lib, c)
    assert "XU2 n_VIN 0 n_5V MYLDO" in d.text and ".subckt MYLDO" in d.text
    with pytest.raises(M.ModelError, match="no `.subckt NOPE`"):
        lib.add_table({"X": {"kind": "subckt", "file": "ldo.lib", "name": "NOPE", "pins": [1]}}, "test", tmp_path)


@needs_ngspice
def test_op_ac_tran(tmp_path):
    nl, lib, c, side, xml = _setup(tmp_path, analyses="""
  [[circuit.analysis]]
  name = "Bias"
  type = "op"
  probes = ["/Amp/Bias/MID", "U1.7"]

  [[circuit.analysis]]
  name = "Sweep"
  type = "ac"
  from = 10
  to = 1e6
  points = 100
  probes = ["U1.1", "OUT2"]

  [[circuit.analysis]]
  name = "Sine"
  type = "tran"
  stop = 0.05
  step = 2e-5
  probes = ["/Amp/OUT1"]
""")
    op, ac, tr = (sim.run(nl, lib, c, a, workdir=tmp_path / "w") for a in c["analysis"])
    assert op.y["/Amp/Bias/MID"] == pytest.approx(2.5, rel=1e-6)
    assert op.y["U1.7"] == pytest.approx(2.0, rel=1e-4)       # 0.1 V, gain 10 then 2
    g = lambda m, p, **k: sim.measure(ac, {"measure": m, "probe": p, **k})
    assert g("gain_db", "U1.1", at=10) == pytest.approx(20.0, abs=0.01)
    assert g("gain_db", "OUT2", at=10) == pytest.approx(20 * math.log10(20), abs=0.02)
    # RC corner at 1/(2 pi 10k 15.9n) = 1001 Hz, well inside the amplifiers' bandwidth
    assert g("f_high", "U1.1") == pytest.approx(1001, rel=0.01)
    assert g("f_low", "U1.1") is None
    assert g("phase_deg", "U1.1", at=1001) == pytest.approx(-45, abs=1)
    # 10 mV at 100 Hz, gain 10 less the RC at 100 Hz
    pp = sim.measure(tr, {"measure": "pp", "probe": "/Amp/OUT1", "from": 0.02})
    assert pp == pytest.approx(0.2 / math.sqrt(1 + (100 / 1001) ** 2), rel=0.01)


@needs_ngspice
def test_noise_kt_over_c(tmp_path):
    """The noise of R1 on C1 integrated over all frequencies is sqrt(kT/C), whatever R is."""
    nl, lib, c, side, xml = _setup(tmp_path, analyses="""
  [[circuit.analysis]]
  name = "Noise"
  type = "noise"
  output = "Net-(R1-Pad2)"
  input = "/Amp/IN"
  from = 1
  to = 1e9
  points = 40
""")
    c = {**c, "refs": ["R1", "C1"], "sheets": []}
    r = sim.run(nl, lib, c, c["analysis"][0], workdir=tmp_path / "w")
    kt = 1.380649e-23 * 300.15
    assert r.extra["onoise_rms"] == pytest.approx(math.sqrt(kt / 15.9e-9), rel=0.02)
    (part, vrms, share), = r.extra["contributors"]               # R1 is the only noisy part
    assert part == "R1" and share == pytest.approx(1) and vrms == pytest.approx(r.extra["onoise_rms"], rel=1e-3)


@needs_ngspice
def test_parasitic_series_l(tmp_path):
    """A series inductance from a kicad-physics loops record resonates with C1 where it should."""
    loops = tmp_path / "board.physics" / "loops"
    loops.mkdir(parents=True)
    (loops / "summary.json").write_text(json.dumps({"loops": [
        {"name": "Cap return loop", "L_nH": 1000.0, "R_mOhm": 50.0},
        {"name": "Other", "L_nH": 1.0, "R_mOhm": 1.0}]}))
    nl, lib, c, side, xml = _setup(tmp_path, circuit_extra="""
refs = ["R1", "C1"]
parasitic = [{ pin = "C1.2", from = "board.physics/loops/summary.json", loop = "cap return" }]
""", analyses="""
  [[circuit.analysis]]
  name = "Sweep"
  type = "ac"
  from = 1e5
  to = 1e8
  points = 400
  probes = ["Net-(R1-Pad2)"]
""")
    c = {**c, "sheets": []}
    d = sim.build(nl, lib, c, base=tmp_path)
    assert "Lpar_C1_2" in d.text and "1e-06" in d.text
    r = sim.run(nl, lib, c, c["analysis"][0], workdir=tmp_path / "w", base=tmp_path)
    f0 = 1 / (2 * math.pi * math.sqrt(1e-6 * 15.9e-9))       # 1.26 MHz: the node is shorted there
    db = 20 * __import__("numpy").log10(abs(r.y["Net-(R1-Pad2)"]))
    fmin = r.x[db.argmin()]
    assert fmin == pytest.approx(f0, rel=0.02)
    with pytest.raises(sim.SimError, match="matches 0 loops"):
        sim.parasitics({"parasitic": [{"pin": "C1.2", "from": "board.physics/loops/summary.json", "loop": "nope"}]},
                       tmp_path)


@needs_ngspice
def test_record_of_one_analysis(tmp_path):
    nl, lib, c, side, xml = _setup(tmp_path, analyses="""
  [[circuit.analysis]]
  name = "Sweep"
  type = "ac"
  from = 10
  to = 1e6
  checks = [
    { probe = "OUT2", measure = "gain_db", at = 100, min = 25, max = 27 },
    { probe = "OUT2", measure = "f_high", min = 2000 },
  ]
""")
    (tmp_path / "amp.kicad_sch").write_text("(kicad_sch)")
    base, done = study.run(tmp_path / "amp.kicad_sch", side, netlist_xml=xml)
    rec = base / "amp-chain"
    s = json.loads((rec / "summary.json").read_text())
    assert s["tool"]["name"] == "kicad-spice" and s["schema"] == 1
    checks = s["analyses"][0]["checks"]
    assert checks[0]["passed"] is True and checks[1]["passed"] is False
    assert s["passed"] is False
    assert (rec / "sweep.png").exists() and (rec / "inputs" / "sweep.cir").exists()
    assert "✗" in (rec / "report.md").read_text()
    assert ".control" in (rec / "inputs" / "sweep.cir").read_text()


@needs_ngspice
def test_output_held_inside_the_rails(tmp_path):
    nl, lib, c, side, xml = _setup(tmp_path, analyses="""
  [[circuit.analysis]]
  name = "Bias"
  type = "op"
  sources = { "/Amp/IN" = 2.5 }
  probes = ["U1.7"]
""")
    r = sim.run(nl, lib, c, c["analysis"][0], workdir=tmp_path / "w")
    assert 4.7 < r.y["U1.7"] < 5.0          # asks for 50 V; the tanh stops it at the rail, less rout's drop


PS_MODEL = """* a made-up model in PSpice style
.SUBCKT PSAMP IN OUT PARAMS: GAIN=10
R_IN    IN  MID R_NOISELESS 1MEG
R_LOAD  MID 0   R_NOISELESS 1MEG
E_GAIN  OUT 0   VALUE={GAIN*V(MID)}
.MODEL R_NOISELESS RES (T_ABS=-273.15)
.ENDS PSAMP
"""


def test_pspice_fixes():
    text, notes = M.pspice_fixes(PS_MODEL)
    assert "R_IN    IN  MID R_NOISELESS 1MEG noisy=0" in text and "R_LOAD  MID 0   R_NOISELESS 1MEG noisy=0" in text
    assert notes == ["2 resistors on a T_ABS=-273.15 (noiseless) model made noiseless with noisy=0"]
    assert M.pspice_fixes(text)[0] == text                     # once only
    assert M._PSPICE.search(PS_MODEL) and not M._PSPICE.search(M.BUILTIN["KS_OPAMP"].replace("params:", ""))


@needs_ngspice
def test_pspice_model_runs_in_compat_mode(tmp_path):
    nl, lib, c, side, xml = _setup(tmp_path, analyses="""
  [[circuit.analysis]]
  name = "Bias"
  type = "op"
  probes = ["+5V"]

  [[circuit.analysis]]
  name = "Noise"
  type = "noise"
  output = "+5V"
  input = "VIN"
  from = 1
  to = 1e4
""")
    (tmp_path / "psamp.lib").write_text(PS_MODEL)
    lib.add_table({"XYZ-LDO": {"kind": "subckt", "file": "psamp.lib", "pins": [1, 3]}}, "test", tmp_path)
    assert lib.entries["XYZ-LDO"].dialect == "pspice"
    c = {**c, "refs": ["U2"], "sheets": [], "sources": {"VIN": "DC 0.25 AC 1"}}
    d = sim.build(nl, lib, c)
    assert d.compat == "psa" and d.notes and "noisy=0" in d.text
    op = sim.run(nl, lib, c, c["analysis"][0], workdir=tmp_path / "w")
    assert op.y["+5V"] == pytest.approx(1.25, rel=1e-6)        # 0.25 V, halved, times 10
    assert (tmp_path / "w" / ".spiceinit").read_text() == "set ngbehavior=psa\n"
    nz = sim.run(nl, lib, c, c["analysis"][1], workdir=tmp_path / "w")
    assert [p for p, _, _ in nz.extra["contributors"]][:1] in ([], ["U2"])
    assert nz.extra["onoise_rms"] < 1e-12                       # both resistors are noiseless
    plain = {**c, "refs": ["R1", "C1"], "sources": {"/Amp/IN": 0}}
    assert sim.build(nl, lib, plain).compat == ""


def test_contributors_by_part():
    text = """onoise_total = 5.0e-06
onoise_total_rr61 = 3.0e-06
onoise_total_d.xu6.x_u43.d1 = 3.0e-06
onoise_total_d.xu6.x_u43.d1_1overf = 3.0e-06
onoise_total_r.xu6.r_r1 = 1.0e-06
onoise_total_jj1 = 0.0
"""
    got = sim.contributors(text)
    assert [g[0] for g in got] == ["U6", "R61", "J1"]
    assert got[0][1] == pytest.approx(math.sqrt(10) * 1e-6) and got[0][2] == pytest.approx(10 / 19)


# --- DNP parts, values and fit -----------------------------------------------------------------------

def test_dnp_part_left_out_unless_fitted(tmp_path):
    nl = N.load(amplifier(tmp_path, alternate=True))
    assert nl.parts["C2"].dnp and not nl.parts["C1"].dnp
    _, lib, c, _, _ = _setup(tmp_path)
    d = sim.build(nl, lib, c)
    assert d.left_out == {"C2": "DNP"} and "CC2" not in d.text
    fitted = sim.build(nl, lib, {**c, "fit": ["C2"]})
    assert fitted.left_out == {} and "CC2 n_Net_R1_Pad2 0 1e-09" in fitted.text
    # fitted for one analysis only
    assert "CC2" in sim.build(nl, lib, c, {"name": "Bias", "type": "op", "probes": ["U1.7"], "fit": ["C2"]}).text


@needs_ngspice
def test_report_names_the_model_of_a_fitted_part(tmp_path):
    _, lib, c, side, _ = _setup(tmp_path)
    nl = N.load(amplifier(tmp_path, alternate=True))
    lib.add_table({"1n": {"kind": "cap", "farad": 2e-9}}, "here", tmp_path)
    for fit, cells in (([], "– | DNP"), (["C2"], "capacitor (farad 2e-09) | simulated")):
        s = study.run_circuit(nl, lib, {**c, "fit": fit}, side, tmp_path / "rec")
        assert ("C2" in s["models"]) == bool(fit)
        assert f"| C2 | 1n | – | {cells} |" in (tmp_path / "rec" / "report.md").read_text(encoding="utf-8")


def test_values_override(tmp_path):
    nl, lib, c, _, _ = _setup(tmp_path)
    d = sim.build(nl, lib, {**c, "values": {"R3": "19k"}})
    assert "RR3 n_Net_U1A_IN n_Amp_OUT1 19000" in d.text
    d = sim.build(nl, lib, c, {"name": "Bias", "type": "op", "probes": ["U1.7"], "values": {"C1": 4.7e-9}})
    assert "CC1 n_Net_R1_Pad2 0 4.7e-09" in d.text
    with pytest.raises(sim.SimError, match="R99"):
        sim.build(nl, lib, {**c, "values": {"R99": "1k"}})


@needs_ngspice
def test_values_change_the_result(tmp_path):
    nl, lib, c, _, _ = _setup(tmp_path, analyses="""
  [[circuit.analysis]]
  name = "Bias"
  type = "op"
  values = { R3 = "19k" }
  probes = ["U1.7"]
""")
    r = sim.run(nl, lib, c, c["analysis"][0], workdir=tmp_path / "w")
    assert r.y["U1.7"] == pytest.approx(4.0, rel=1e-3)          # 0.1 V, gain 20 then 2


# --- what moved since the last record ----------------------------------------------------------------

def test_moved():
    assert study.moved(None, 1.0, "pp") == "new"
    assert study.moved({"value": 50.0}, 50.0, "peak_db") == "same"
    assert study.moved({"value": 50.0}, 50.25, "peak_db") == "+0.25 dB"
    assert study.moved({"value": -45.0}, -47.0, "phase_deg") == "-2.00 °"
    assert study.moved({"value": 2.0}, 2.1, "v") == "+5.0 %"
    assert study.moved({"value": 2.0}, 2.0001, "v") == "same"
    assert study.moved({"value": None}, 1.0, "f_low") == "changed"
    assert study.moved({"value": None}, None, "f_low") == "same"
    assert study.moved({"value": 0.0}, 0.0, "mean") == "same"


def test_schematic_hash_covers_every_sheet(tmp_path):
    root = tmp_path / "top.kicad_sch"
    root.write_text('(kicad_sch (sheet (property "Sheetname" "Amp") (property "Sheetfile" "amp.kicad_sch")))')
    sub = tmp_path / "amp.kicad_sch"
    sub.write_text("(kicad_sch)")
    assert [f.name for f in study.schematic_files(root)] == ["top.kicad_sch", "amp.kicad_sch"]
    h = study.schematic_hash(root)
    sub.write_text("(kicad_sch (wire))")
    assert study.schematic_hash(root) != h


# --- the record, the status and the CLI --------------------------------------------------------------

ALL_FOUR = """
  [[circuit.analysis]]
  name = "Bias"
  type = "op"
  probes = ["/Amp/Bias/MID", "U1.7"]
  checks = [{ probe = "U1.7", measure = "v", min = 1.9, max = 2.1 }]

  [[circuit.analysis]]
  name = "Sweep"
  type = "ac"
  from = 10
  to = 1e6
  checks = [
    { probe = "OUT2", measure = "gain_db", at = 100, min = 25, max = 27 },
    { probe = "OUT2", measure = "f_high", min = 2000 },
  ]

  [[circuit.analysis]]
  name = "Sine"
  type = "tran"
  stop = 0.03
  step = 2e-5
  probes = ["/Amp/OUT1", "OUT2"]
  checks = [{ probe = "OUT2", measure = "pp", from = 0.01, max = 1 }]

  [[circuit.analysis]]
  name = "Noise"
  type = "noise"
  output = "OUT2"
  input = "/Amp/IN"
  from = 1
  to = 1e5
"""


@needs_ngspice
def test_record(tmp_path):
    nl, lib, c, side, xml = _setup(tmp_path, analyses=ALL_FOUR)
    sch = tmp_path / "amp.kicad_sch"
    sch.write_text("(kicad_sch)")
    base, done = study.run(sch, side, netlist_xml=xml, command="kicad-spice run amp.kicad_sch")
    rec = base / "amp-chain"
    s = json.loads((rec / "summary.json").read_text())
    assert s["tool"]["name"] == "kicad-spice" and s["schema"] == 1 and s["check"] == "spice"
    assert s["status"] == "fail" and s["passed"] is False and s["since"] is None
    op, ac, tr, nz = s["analyses"]
    assert op["checks"][0]["passed"] is True and op["voltages"]["/Amp/Bias/MID"] == pytest.approx(2.5, rel=1e-6)
    assert ac["checks"][0]["passed"] is True and ac["checks"][1]["passed"] is False
    assert tr["checks"][0]["passed"] is True
    assert nz["contributors"][0]["part"] in ("R1", "R2", "R3", "R4", "R5") and nz["onoise_rms"] > 0
    assert s["models"] == {"U1": "XYZ-AMP2"} and s["left_out"] == {}
    for f in ("bias.png", "sweep.png", "sine.png", "noise.png", "inputs/sweep.cir", "inputs/amp.spice.toml"):
        assert (rec / f).exists(), f
    assert ".control" in (rec / "inputs" / "sweep.cir").read_text()
    md = (rec / "report.md").read_text()
    assert "✗" in md and "1 of 4 limits not met" in md and "Results at a glance" in md
    assert "This is the first record of this circuit." in md
    assert "No figure of the schematic sheets: " in md          # no kicad-cli here to plot them
    assert "| U1 | DUALAMP | XYZ-AMP2 | built-in single-pole op amp" in md
    assert "`kicad-spice run amp.kicad_sch`" in md
    # a second run, nothing changed: every result is the same, the record says so
    study.run(sch, side, netlist_xml=xml)
    s = json.loads((rec / "summary.json").read_text())
    assert s["since"]["moved"] == 0 and s["since"]["changed"] == []
    assert all(ch["since"] == "same" for a in s["analyses"] for ch in a["checks"] if "since" in ch)
    assert "Nothing has moved since the record of" in (rec / "report.md").read_text()


@needs_ngspice
def test_record_notes_what_moved(tmp_path):
    nl, lib, c, side, xml = _setup(tmp_path, analyses=ALL_FOUR)
    sch = tmp_path / "amp.kicad_sch"
    sch.write_text("(kicad_sch)")
    study.run(sch, side, netlist_xml=xml)
    side.write_text(side.read_text().replace('exclude = ["TP*"]', 'exclude = ["TP*"]\nvalues = { R5 = "2k" }'))
    _, done = study.run(sch, side, netlist_xml=xml)
    s = done[0][1]
    assert s["since"]["changed"] == ["the sidecar"] and s["since"]["moved"] >= 3
    bias = s["analyses"][0]["checks"][0]
    assert bias["value"] == pytest.approx(3.0, rel=1e-3) and bias["since"] == "+50.0 %"
    assert s["analyses"][1]["checks"][0]["since"].endswith(" dB")


@needs_ngspice
def test_failed_run_keeps_its_deck(tmp_path):
    nl, lib, c, side, xml = _setup(tmp_path, analyses="""
  [[circuit.analysis]]
  name = "Broken"
  type = "op"
  sources = { "+5V" = "DC 5 SIN(" }
  probes = ["U1.7"]
""")
    sch = tmp_path / "amp.kicad_sch"
    sch.write_text("(kicad_sch)")
    base, done = study.run(sch, side, netlist_xml=xml)
    s = done[0][1]
    assert s["status"] == "error" and "error" in s["analyses"][0]
    rec = base / "amp-chain"
    assert (rec / "inputs" / "broken.cir").exists()
    assert "ngspice did not finish" in (rec / "report.md").read_text()


@needs_ngspice
def test_status(tmp_path):
    nl, lib, c, side, xml = _setup(tmp_path, analyses=ALL_FOUR.replace("min = 2000", "min = 500"))
    sch = tmp_path / "amp.kicad_sch"
    sch.write_text("(kicad_sch)")
    rows, ok = study.status(sch, side)
    assert not ok and rows == [{"circuit": "Amp chain", "record": None, "status": None, "stale": []}]
    study.run(sch, side, netlist_xml=xml)
    rows, ok = study.status(sch, side)
    assert ok and rows[0]["status"] == "ok" and rows[0]["stale"] == []
    sch.write_text("(kicad_sch (wire))")
    rows, ok = study.status(sch, side)
    assert not ok and rows[0]["stale"] == ["the schematic has changed"]
    side.write_text(side.read_text().replace("gbw = 10e6", "gbw = 20e6"))
    rows, ok = study.status(sch, side)
    assert rows[0]["stale"] == ["the schematic has changed", "the sidecar has changed", "a model has changed"]


@needs_ngspice
def test_cli(tmp_path, capsys):
    from kicad_spice.cli import main
    nl, lib, c, side, xml = _setup(tmp_path, analyses=ALL_FOUR)
    sch = tmp_path / "amp.kicad_sch"
    sch.write_text("(kicad_sch)")
    common = [str(sch), "--sidecar", str(side)]
    assert main(["status", *common]) == 1
    assert "NO RECORD" in capsys.readouterr().out
    assert main(["run", *common, "--netlist", str(xml), "--no-record"]) == 1      # f_high misses its limit
    out = capsys.readouterr().out
    assert "not recorded (--no-record)" in out and "✗ Sweep: low corner" not in out and "✗ Sweep: high corner" in out
    assert not (tmp_path / "amp.spice").exists()
    assert main(["run", *common, "--netlist", str(xml)]) == 1
    assert (tmp_path / "amp.spice" / "amp-chain" / "report.html").exists()
    s = json.loads((tmp_path / "amp.spice" / "amp-chain" / "summary.json").read_text())
    assert s["command"].startswith("kicad-spice run ")
    assert main(["status", *common, "--json", str(tmp_path / "st.json")]) == 1   # recorded, but failing
    assert "| Amp chain |" in capsys.readouterr().out
    assert json.loads((tmp_path / "st.json").read_text())["records"][0]["status"] == "fail"
    assert main(["parts", *common, "--netlist", str(amplifier(tmp_path, alternate=True)), "--sheet", "/Amp/"]) == 0
    out = capsys.readouterr().out
    assert "DNP: left out" in out and "opamp (XYZ-AMP2)" in out
    assert main(["guide"]) == 0 and capsys.readouterr().out.startswith("# Running a study with kicad-spice")
    assert main(["run", *common, "--netlist", str(xml), "--circuit", "nothing"]) != 0


# --- figures -----------------------------------------------------------------------------------------

def test_sheet_pages_and_figure(tmp_path):
    from kicad_spice import sheets
    nl = N.load(amplifier(tmp_path))
    assert sheets.pages(nl, ["/Amp/"], ["R6", "U2"]) == ["2", "3", "4"]
    assert sheets.pages(nl, [], ["R1"]) == ["2"]
    with pytest.raises(sheets.NoSheet):
        sheets.render(tmp_path / "amp.xml", ["2"])
    img = __import__("numpy").full((300, 600, 3), 255, dtype="uint8")
    img[100:200, 100:500] = 0
    sheets.figure("Amp: the schematic it was cut from", [("2", img)], ["Page 2: /Amp/"], ["9 parts"],
                  tmp_path / "s.png")
    assert (tmp_path / "s.png").stat().st_size > 1000


@needs_ngspice
def test_placeholder_model_is_flagged(tmp_path):
    nl, lib, c, side, xml = _setup(tmp_path, analyses=ALL_FOUR)
    side.write_text(side.read_text().replace('aol_db = 120', 'aol_db = 120\nplaceholder = "values from a similar part"'))
    sch = tmp_path / "amp.kicad_sch"
    sch.write_text("(kicad_sch)")
    _, done = study.run(sch, side, netlist_xml=xml)
    s = done[0][1]
    assert s["placeholders"] == {"U1": "values from a similar part"}
    md = (tmp_path / "amp.spice" / "amp-chain" / "report.md").read_text()
    assert "Placeholder models: U1 (XYZ-AMP2): values from a similar part." in md
    assert "PLACEHOLDER: values from a similar part" in md
    _, lib2 = study.load_sidecar(side)
    assert "placeholder" not in lib2.entries["XYZ-AMP2"].params        # not passed to the model as a parameter
