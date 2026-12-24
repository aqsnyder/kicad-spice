# kicad-spice

Circuit simulation from a KiCad schematic. The tool takes the netlist from the schematic with kicad-cli, gives each part a model (R, C and L by themselves, everything else from your model library), cuts out the circuit you name, and runs named analyses in ngspice against limits. Every run writes a study record that can go into the design data. kicad-spice is a sibling of [kicad-physics](https://github.com/aqsnyder/kicad-physics), which works on the board's copper, and it writes the same kind of record.

```
kicad-spice status board.kicad_sch           # are the records there, passing, and made from this schematic?
kicad-spice run    board.kicad_sch           # every circuit in board.spice.toml -> board.spice/<circuit>/
kicad-spice run    board.kicad_sch --no-record   # try a change against the record without writing one
kicad-spice parts  board.kicad_sch --sheet /Amp/ --pins    # which parts, which nets, which model each takes
kicad-spice deck   board.kicad_sch --circuit amp --analysis sweep   # the ngspice deck it would run
kicad-spice guide                            # how to run a study, for a person or an agent
```

You need ngspice on the PATH, or `NGSPICE` set to its path. You also need kicad-cli on the PATH, `KICAD_CLI` set to it, or `KICAD_SPICE_IMAGE` set to a KiCad Docker image (for example `kicad/kicad:10.0.9`). If none of these is available, pass `--netlist` with a KiCad XML netlist you exported yourself. For the figure of the schematic sheets in each record, install the `sheets` extra: `pip install "kicad-spice[sheets]"`.

KiCad 9, 10 and 11 all work, and give the same results for the same schematic (tested with 9.0.9, 10.0.9 and 11.0.0 RC1). KiCad must be as new as the one that saved the schematic: an older one cannot read it, and the tool stops. When only a sheet below the root is too new, kicad-cli leaves out its parts and reports success; the tool compares the netlist with the sheet files, stops, and names the parts and the sheet. It also stops at a damaged or missing sheet file. Of a project with several sheets at the top (KiCad 10 and 11), KiCad 9 reads only the first, so the tool stops with it if the others have parts. Saving a schematic in a newer KiCad rewrites its files, so its records are then out of date until the next run.

Exit status: 0 when every limit is met, 1 when a limit is not met or a run did not finish (for `status`: a record is missing, failing or out of date), 2 when the schematic, the sidecar or a model could not be used.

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
values  = { R12 = "22k" }                # try another value without touching the schematic
fit     = ["C9"]                         # simulate a part marked DNP as if fitted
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

An analysis can also set its own `values` and `fit`. Parts marked DNP in the schematic are left out unless `fit` names them.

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

A part with no model is left out, and the report says which parts were left out.

A part marked "Exclude from simulation" in the schematic, or on a sheet that is marked so, is left out too. Only KiCad 11 writes that mark into the netlist, so the tool reads it from the `.kicad_sch` files, and all three KiCads give the same circuit. A netlist from KiCad 9 or 10 that is given without its schematic cannot say which parts are marked, and they are simulated: leave them out with `exclude`. The same goes for parts that only a rule area marks, with KiCad 9 and 10.

A model you wrote yourself in place of the maker's can say so with `placeholder = "why"`. The report then names the part at the top, marks it in the parts table, and warns when most of a noise result comes from it.

**Vendor models written for PSpice** run as they are. Most op-amp, switch and MOSFET models from the big vendors are written this way. When a model uses PSpice-only syntax (`PARAMS:`, `VALUE={...}`, `LIMIT(...)`, `T_ABS`), the run switches on ngspice's PSpice mode (`ngbehavior=psa`, written to a `.spiceinit` beside the deck). You can also force it per entry with `dialect = "pspice"`. The mode leaves one thing wrong, and the tool mends it: a vendor's "noiseless" resistors, those on a `T_ABS=-273.15` model, get ngspice's `noisy=0`. Without that fix, those internal resistors swamp the model's own noise sources. In one op-amp model the noise came out a thousand times too high.

**No vendor models are shipped with the tool.** Many vendors' licences forbid passing their models on, so keep them in your own library folder.

## Layout parasitics

A `parasitic` entry puts a series L and R between a part's pin and its net. You can give the values with `henry` and `ohm`, or take them from a kicad-physics loops record with `from` and `loop`. The loop's inductance and resistance then come straight from the copper of the board.

## The record

Each circuit gets a study record in `<schematic>.spice/<circuit>/`, the same kind kicad-physics writes, meant to be committed beside the schematic:

- `report.html` (one file, figures inline) and `report.md`, the same text: a pass or fail line, any placeholder models, then
  - the schematic sheets the circuit was cut from, plotted by kicad-cli (each needs a page number of its own);
  - **results at a glance**: every measure, its limit, and how far it moved since the last record;
  - a section per analysis with its figure: bias points drawn against the supply rails, a Bode plot with the 3 dB band and the limits, the transient waveforms with the window the measures read, and the noise density beside a bar chart of each part's share of the output noise;
  - the circuit: parts simulated and left out (and why), nets held and nets left open, and every part with the model it took;
  - where it came from: checksums of the schematic (all its sheets), the sidecar and the models, the git commit, the ngspice and kicad-cli versions, and the command.
- `summary.json`: the same results for a program, with a schema number.
- `inputs/`: the sidecar and each run's deck, with the model text inline, so `ngspice -b <run>.cir` inside `inputs/` repeats a run without this tool. A run that failed keeps its deck too.

The figures below come from the made-up two-stage amplifier the tests use (`python docs/make_figures.py` draws them again).

![Bias points: each probed node's DC voltage on a track between the rails, with the allowed range of the one limit](docs/op-figure.png)

![Frequency response: gain and phase at two probes, the band within 3 dB of the peak shaded, a gain limit at 100 Hz and a limit on the high corner](docs/ac-figure.png)

![A transient run: the waveform at each probe, the window the measures read shaded, and the limit on the output's maximum](docs/tran-figure.png)

![Output noise: the density at the output and referred to the input, and each part's share of the output noise power](docs/noise-figure.png)

`kicad-spice status` compares each record with the schematic, the sidecar and the models as they are now, and calls a record STALE when any of them changed. `kicad-spice guide` prints the order of work and what to check before trusting a number (it is the file `src/kicad_spice/guide.md`).

## Licence

MIT.
