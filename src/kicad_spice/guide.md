# Running a study with kicad-spice

For a person or an agent working on a KiCad schematic. `kicad-spice guide` prints this text.

## The order of work

1. **See where things stand.** `kicad-spice status BOARD.kicad_sch` says, without running anything,
   whether each circuit in the sidecar has a study record, whether it passed, and whether it was made
   from the schematic, the sidecar and the models as they are now. A record marked STALE describes an
   older design. The checksum covers every sheet file of the schematic, so a change on any sheet counts.
2. **Look at what the circuit is made of.** `kicad-spice parts BOARD.kicad_sch --sheet /Amp/ --pins`
   lists each part, its value, its part number, the model it would take and the net on each pin. A
   part marked `NO MODEL` will be left out of the run. Fix that before you trust any result (see
   "Models" below).
3. **Change the schematic or the sidecar, save.** The tool reads the schematic as saved.
4. **Try the change against the record.** `kicad-spice run BOARD.kicad_sch --no-record` runs every
   circuit and says, under each result, what moved since the record in `BOARD.spice/`, without
   touching that record. `--circuit TEXT` narrows a run to the circuits whose name contains TEXT.
   Repeat steps 3 and 4 until the circuit does what you want.
5. **Record it.** `kicad-spice run BOARD.kicad_sch` writes the records. Commit them in the same commit
   as the schematic, so the record's checksum matches the schematic beside it.

`kicad-spice deck BOARD.kicad_sch --circuit TEXT --analysis TEXT` prints the ngspice deck a run would
use. Read it when a number looks wrong: every part, every source and every model is in it.

## Reading a record

`BOARD.spice/<circuit>/report.html` (and `report.md`, the same text) opens with a line that says
whether every limit was met, then:

- **The schematic sheets** the circuit was cut from, as kicad-cli plots them. The figure needs
  kicad-cli, `pip install kicad-spice[sheets]` and a page number of its own for each sheet; without
  them the report says why it is missing.
- **Results at a glance**: every measure of every analysis, its limit, and how far it moved since
  the last record (a difference in dB and degrees, a percentage for everything else).
- **One section per analysis**, each with a figure:
  - `op`: each probed node's voltage drawn against the held supplies, so a node sitting on a rail
    shows at once;
  - `ac`: gain and phase, the band within 3 dB of the peak shaded, the peak marked, limits drawn;
  - `tran`: the waveform at each probe, the window the measures look at shaded;
  - `noise`: the output and input-referred noise density, and a bar for each part's share of the
    output noise, loudest first.
- **The circuit**: which parts were simulated and which were left out and why, the nets held by
  sources, the nets left open, and a table of every part with the model it took.
- **Where this came from**: the schematic's checksum and git commit, the models' checksum, the
  ngspice and kicad-cli versions and the command that made the record.

`summary.json` holds the same results for a program to read. `inputs/` holds the sidecar and each
run's deck, with every model's text inline: `ngspice -b <analysis>.cir` inside `inputs/` repeats a run
without this tool.

## Before you trust a number

- **Read the "Left out" row.** A part with no model, a DNP part and a part marked "Exclude from
  simulation" are all left out of the run, and the circuit around them changes. A left-out op amp or
  regulator usually means the result is meaningless. A netlist from KiCad 9 or 10 does not say which
  parts are marked: give the schematic too, or name them in `exclude`.
- **Read the "left open" row.** A net the circuit shares with a part outside it, and that no source
  holds, is left floating. Usually it is a supply or a reference that wants a `sources` entry. An open
  net at an ADC or a connector pin is often right.
- **DNP parts are left out.** A part marked Do Not Populate is not fitted on the board, so it is not
  in the run. To try it fitted, list it in `fit`, on the circuit or on one analysis. To try another
  value, use `values = { R12 = "22k" }`. Both are named in the report.
- **A placeholder model is a guess.** When a part has no vendor model and you write one yourself, say
  so in a comment in the sidecar and in the model file, and do not trust a result that depends mostly
  on it. A noise run says which parts the noise comes from: if your placeholder is at the top, the
  total is your guess.
- **PSpice models run in ngspice's PSpice mode.** The circuit table says when that mode was used.
  The tool makes a vendor's "noiseless" resistors noiseless (`noisy=0`); the model note in the
  circuit table says how many. If a vendor's model gives a noise density far from its data sheet, look
  for other parts of the model that ngspice reads differently.
- **Check a vendor model's limits.** Some models only work inside a narrow window of supply voltage
  or temperature and do something odd outside it (one analog switch model only switches between 4.9
  and 5.1 V). Read the header of the model file.
- **`ngspice did not finish`** means the operating point did not converge, or the deck is wrong. The
  record keeps the deck that failed: run `ngspice -b <analysis>.cir` inside `inputs/` to see ngspice's
  own messages.
  Floating nodes are the usual cause: hold the net, or set `rshunt = 1e12` on the circuit to put a
  large resistor to ground on every node (it can upset some vendor models, so it is off by default).

## Naming a circuit

A circuit goes in `BOARD.spice.toml` as a `[[circuit]]` table. Cut it out by sheet (`sheets`, every
part on the sheet and the sheets below it), by reference (`refs`, patterns such as `R7*`), or both,
and drop parts with `exclude`. Hold its supplies and its input with `sources`: a number is a DC
voltage, a string is any ngspice source text (`"DC 0 AC 1"`, `"PULSE(0 3.3 1m 1u 1u 5m 10m)"`).

Then add a `[[circuit.analysis]]` table for each run, with `checks` once you know what the circuit
should do. To set a limit on an existing design, measure first (no `checks`, or checks with no `min`
or `max`), then set limits a little outside the measured values, so a later change that makes it
worse fails.

| Analysis | Asks | Measures |
|---|---|---|
| `op` | the DC voltage at each probe | `v` |
| `ac` | `from`, `to` (Hz), `points` a decade | `peak_db`, `peak_hz`, `gain_db` and `phase_deg` (with `at`), `f_low`, `f_high` |
| `tran` | `stop`, optional `step` (s) | `max`, `min`, `pp`, `mean`, `rms`, `final`, each with optional `from` and `to` (s) |
| `noise` | `output`, `input` (a held net), `from`, `to` | `onoise_rms`, `inoise_rms` |

A probe is a net name or `REF.PIN`. Write each check as
`{ probe = "U3.7", measure = "peak_db", min = 48 }`.

## Models

Resistors, capacitors and inductors take their value. Everything else needs an entry in a model
library (a folder with a `models.toml`, named in `libraries`) or in the sidecar's own `[models]`,
looked up by part number, then library symbol, then value. Get vendor models from the vendor's product
page: a part's "Design tools and simulation" or "Models" section usually has a PSpice or SPICE file.
Keep them in your own library folder, not in a public repository, as most vendors' terms forbid passing
them on. Write the file's source and version beside it.

A layout parasitic (a series L and R from a kicad-physics loops record) goes on the circuit as
`parasitic = [{ pin = "C4.2", from = "BOARD.physics/loops/summary.json", loop = "C4 return" }]`.
