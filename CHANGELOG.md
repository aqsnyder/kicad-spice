# Changelog

All notable changes to this project are documented here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and the project uses
[Semantic Versioning](https://semver.org/).

## [Unreleased]

Nothing is released yet. The version in the code is 0.1.0.dev0.

### Added

- `kicad-spice run`: the circuits of a sidecar (`<schematic>.spice.toml`) cut out of a KiCad schematic, each part with
  a model from your library, run in ngspice (`op`, `ac`, `tran`, `noise`) against limits, with a study record for each.
- `kicad-spice status`, `parts`, `deck` and `guide`.
- Vendor models written for PSpice, layout parasitics from a kicad-physics record, DNP parts, placeholder models.
- KiCad 9, 10 and 11, with the same results for the same schematic. Tested with 9.0.9, 10.0.9 and 11.0.0 RC1.
- The checksum of the schematic, and so `status`, covers every top sheet of a project that has several (KiCad 10
  and 11).

### Fixed

- A part marked "Exclude from simulation" was simulated with KiCad 9 and 10 and left out with KiCad 11, because only
  KiCad 11 writes the mark into the netlist. It is now read from the schematic and left out with all three. Run a
  circuit again if it has such a part and its record was made with KiCad 9 or 10: `status` cannot tell.
- `parts` says which parts are excluded from simulation, and gives a pin the same name whichever KiCad wrote the
  netlist.
- The figure of the schematic sheets took a sheet's place in the netlist for its page number, and could show the wrong
  sheet. It now goes by the page numbers in the schematic. When a sheet has none, or shares it with another sheet, the
  report says so and has no figure.
- kicad-cli leaves out a sheet file that it cannot read, such as one that a newer KiCad saved, and reports success, and
  the circuit was simulated without those parts. The run now stops when a part of the schematic is not in the netlist,
  and names the part and its sheet file. It also stops when a sheet file is missing.
- The report names the model of a DNP part that `fit` puts into the run, and a change of that model makes the record
  out of date.
