import json
import math
import shutil

import pytest

from kicad_spice import models as M
from kicad_spice import netlist as N
from kicad_spice import sim, study
from kicad_spice.values import parse

from netlists import AMP_MODELS, amplifier

needs_ngspice = pytest.mark.skipif(not shutil.which("ngspice"), reason="ngspice not installed")


@pytest.mark.parametrize("text,value", [
    ("4u7", 4.7e-6), ("1k5", 1500), ("9M09", 9.09e6), ("0R", 0), ("0R1", 0.1), ("1u0", 1e-6), ("2.8Meg", 2.8e6),
    ("470nF", 470e-9), ("10 kOhm", 1e4), ("100", 100), ("33p", 33e-12), ("470n 50V", 470e-9), ("15n9", 15.9e-9),
    ("10m", 10e-3), ("1.5", 1.5)])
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
def test_record(tmp_path):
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
