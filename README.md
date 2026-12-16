# kicad-spice

Circuit simulation from a KiCad schematic. The tool takes the netlist from the schematic with kicad-cli, gives each part a model (R, C and L by themselves, everything else from your model library), cuts out the circuit you name, and runs named analyses in ngspice against limits. Every run writes a study record that can go into the design data. kicad-spice is a sibling of [kicad-physics](https://github.com/aqsnyder/kicad-physics), which works on the board's copper, and it writes the same kind of record.

```
kicad-spice run   board.kicad_sch            # every circuit in board.spice.toml -> board.spice/<circuit>/
kicad-spice parts board.kicad_sch --sheet /Amp/ --pins    # which parts, which nets, which model each takes
kicad-spice deck  board.kicad_sch --circuit amp --analysis sweep   # the ngspice deck it would run
```

You need ngspice on the PATH, or `NGSPICE` set to its path. You also need kicad-cli on the PATH, `KICAD_CLI` set to it, or `KICAD_SPICE_IMAGE` set to a KiCad Docker image (for example `kicad/kicad:9.0.8`). If none of these is available, pass `--netlist` with a KiCad XML netlist you exported yourself.

## The sidecar

```toml
libraries = ["../spice-models"]          # folders, each with a models.toml

[[circuit]]
name    = "Input amplifier"
sheets  = ["/Amp/"]                      # every part on this sheet and the sheets below it
refs    = ["R12"]                        # and/or parts by reference pattern
exclude = ["TP*", "U9"]
sources = { "+3V3" = 3.3, "EN" = 0, "/Amp/IN" = "DC 0 AC 1" }  # nets held by sources (number = DC)
params  = { sig = "100u" }               # .param values the models can use
# rshunt = 1e12                          # optional: a resistor to ground on every node, for floating nodes
parasitic = [{ pin = "C4.2", from = "board.physics/loops/summary.json", loop = "C4 return" }]

  [[circuit.analysis]]
  name = "Frequency response"
  type = "ac"                            # op, ac, tran, noise
  from = 0.01
  to = 1e4
  probes = ["U3.7"]                      # a net name, or REF.PIN
  checks = [
    { probe = "U3.7", measure = "peak_db", min = 48 },
    { probe = "U3.7", measure = "f_low", max = 0.3 },
  ]
```

Measures: `op` gives `v`; `ac` gives `peak_db`, `peak_hz`, `gain_db` and `phase_deg` (with `at`), and `f_low` and `f_high`, which are 3 dB below the peak (`below_peak_db` changes that); `tran` gives `max`, `min`, `pp`, `mean`, `rms` and `final` (with optional `from` and `to` in seconds); `noise` gives `onoise_rms` and `inoise_rms` over the sweep. An analysis can set its own `sources` and `params`. A noise run also breaks the output noise down by schematic part, loudest first.

Any net of the circuit that is shared with a part outside it, and that no source holds, is left open. The report lists those nets, so a missing source is easy to see.

## Models

Resistors, capacitors and inductors become R, C and L elements from their value, written the way KiCad writes it (`4u7`, `1k5`, `9M09`, `2.8Meg`). For any other part, the tool looks for an entry by manufacturer part number (the `MPN` field), then by library symbol, then by value:

```toml
[models."OPAX123"]
kind  = "opamp"                     # a built-in single-pole op amp: gbw, aol_db, rout, vos, headroom
units = [[3, 2, 8, 4, 1], [5, 6, 8, 4, 7]]   # pins in model order (+in -in v+ v- out), one list per unit
gbw   = 5e6

[models."FERRITE-0603"]
kind = "res"                        # also: short, cap, ind (with an optional ohm for its resistance), open
ohm  = 0.3

[models."VENDOR-PART"]
kind = "subckt"
file = "vendor/part.lib"            # or spice = '''.subckt ...'''
name = "PART"
pins = [1, 2, 3, 4]                 # symbol pin numbers in the order of the .subckt line
```

A part with no model is left out, and the report says which parts were left out. A part whose `Sim.Enable` field is 0 is also left out.

**Vendor models written for PSpice** run as they are. Most op-amp, switch and MOSFET models from the big vendors are written this way. When a model uses PSpice-only syntax (`PARAMS:`, `VALUE={...}`, `LIMIT(...)`, `T_ABS`), the run switches on ngspice's PSpice mode (`ngbehavior=psa`, written to a `.spiceinit` beside the deck). You can also force it per entry with `dialect = "pspice"`. The mode leaves one thing wrong, and the tool mends it: a vendor's "noiseless" resistors, those on a `T_ABS=-273.15` model, get ngspice's `noisy=0`. Without that fix, those internal resistors swamp the model's own noise sources. In one op-amp model the noise came out a thousand times too high.

**No vendor models are shipped with the tool.** Many vendors' licences forbid passing their models on, so keep them in your own library folder.

## Layout parasitics

A `parasitic` entry puts a series L and R between a part's pin and its net. You can give the values with `henry` and `ohm`, or take them from a kicad-physics loops record with `from` and `loop`. The loop's inductance and resistance then come straight from the copper of the board.

## The record

`<schematic>.spice/<circuit>/` holds `report.md`, `report.html`, `summary.json`, a figure for each analysis, and `inputs/`. The `inputs/` folder has the sidecar and each run's deck. A deck holds its model text inline, so `ngspice -b inputs/<run>.cir` repeats a run without this tool. The record names the schematic by checksum and git commit, and it says when the schematic has changed since the last record.

## Licence

MIT.
