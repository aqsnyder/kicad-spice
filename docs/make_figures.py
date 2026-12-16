"""Draw the README's figures from the made-up amplifier the tests use (tests/netlists.py).

    python docs/make_figures.py        (needs ngspice; writes docs/*-figure.png)
"""
import shutil
import sys
import tempfile
from pathlib import Path

here = Path(__file__).resolve().parent
sys.path.insert(0, str(here.parent / "tests"))

from netlists import AMP_MODELS, amplifier  # noqa: E402

from kicad_spice import study  # noqa: E402

SIDECAR = AMP_MODELS + """
[[circuit]]
name = "Amp chain"
sheets = ["/Amp/"]
exclude = ["TP*"]
sources = { "+5V" = 5.0, "/Amp/IN" = "DC 0.1 AC 1 SIN(0.1 10m 100)" }

  [[circuit.analysis]]
  name = "Bias points"
  type = "op"
  probes = ["/Amp/Bias/MID", "Net-(R1-Pad2)", "/Amp/OUT1", "OUT2"]
  checks = [{ probe = "OUT2", measure = "v", min = 1.5, max = 2.5 }]

  [[circuit.analysis]]
  name = "Frequency response"
  type = "ac"
  from = 10
  to = 1e6
  probes = ["/Amp/OUT1", "OUT2"]
  checks = [
    { probe = "OUT2", measure = "gain_db", at = 100, min = 25, max = 27 },
    { probe = "OUT2", measure = "f_high", min = 800 },
  ]

  [[circuit.analysis]]
  name = "100 Hz sine, 10 mV"
  type = "tran"
  stop = 0.05
  step = 2e-5
  probes = ["/Amp/OUT1", "OUT2"]
  checks = [{ probe = "OUT2", measure = "max", from = 0.02, max = 2.5 }]

  [[circuit.analysis]]
  name = "Output noise"
  type = "noise"
  output = "OUT2"
  input = "/Amp/IN"
  from = 10
  to = 1e5
"""

with tempfile.TemporaryDirectory() as tmp:
    tmp = Path(tmp)
    xml = amplifier(tmp)
    side = tmp / "amp.spice.toml"
    side.write_text(SIDECAR)
    sch = tmp / "amp.kicad_sch"
    sch.write_text("(kicad_sch)")
    base, _ = study.run(sch, side, netlist_xml=xml)
    rec = base / "amp-chain"
    for src, dst in (("bias-points", "op"), ("frequency-response", "ac"), ("100-hz-sine-10-mv", "tran"),
                     ("output-noise", "noise")):
        shutil.copy(rec / f"{src}.png", here / f"{dst}-figure.png")
        print(here / f"{dst}-figure.png")
