"""Made-up schematics, written as KiCad XML netlists, for the tests."""
from xml.sax.saxutils import escape


def xml(parts, nets, sheets=None, tool=""):
    """parts: [(ref, value, lib, sheet, {field: text})], a field whose text is None written as a bare
    property the way KiCad writes DNP; nets: {name: [(ref, pin, pinfunction or None)]};
    sheets: {sheet path by name: page number}; tool: the KiCad that wrote it, e.g. Eeschema 9.0.9."""
    out = ['<?xml version="1.0" encoding="utf-8"?>', '<export version="E">']
    if sheets or tool:
        out.append("<design>" + f"<tool>{tool}</tool>" * bool(tool)
                   + "".join(f'<sheet number="{n}" name="{escape(name)}" tstamps="/"/>'
                             for name, n in (sheets or {}).items()) + "</design>")
    out.append("<components>")
    for ref, value, lib, sheet, fields in parts:
        named = {k: v for k, v in fields.items() if v is not None}
        bare = [k for k, v in fields.items() if v is None]
        out.append(f'<comp ref="{escape(ref)}"><value>{escape(value)}</value>'
                   f'<libsource lib="Device" part="{escape(lib)}"/>'
                   + "".join(f'<property name="{escape(k)}"/>' for k in bare)
                   + f'<sheetpath names="{escape(sheet)}" tstamps="/"/>'
                   + ("<fields>" + "".join(f'<field name="{escape(k)}">{escape(v)}</field>' for k, v in named.items())
                      + "</fields>" if named else "") + "</comp>")
    out.append("</components><nets>")
    for i, (name, nodes) in enumerate(nets.items(), 1):
        out.append(f'<net code="{i}" name="{escape(name)}">'
                   + "".join(f'<node ref="{r}" pin="{p}"' + (f' pinfunction="{escape(f)}"' if f else "") + "/>"
                             for r, p, f in nodes) + "</net>")
    out.append("</nets></export>")
    return "\n".join(out)


def amplifier(tmp, alternate=False):
    """A filter and a two-stage non-inverting amplifier on /Amp/, a supply part on /Power/.

    IN -R1 10k- A -C1 15.9n- GND          (RC low pass, corner 1 kHz)
    U1A: +in = A, -in = FB1, out = OUT1;  R2 1k FB1-GND, R3 9k OUT1-FB1   (gain 10)
    U1B: +in = OUT1, -in = FB2, out = OUT2; R4 1k FB2-GND, R5 1k OUT2-FB2 (gain 2)
    R6 100k / R7 100k divider from +5V to MID (op point), U2 the regulator with no model.
    With `alternate`, C2 (1n, marked DNP) sits beside C1, as a footprint for a value not fitted.
    """
    parts = [
        ("R1", "10k", "R", "/Amp/", {}), ("C1", "15n9", "C", "/Amp/", {}),
        ("R2", "1k", "R", "/Amp/", {}), ("R3", "9k", "R", "/Amp/", {}),
        ("R4", "1k", "R", "/Amp/", {}), ("R5", "1k", "R", "/Amp/", {}),
        ("U1", "DUALAMP", "DUALAMP", "/Amp/", {"MPN": "XYZ-AMP2"}),
        ("R6", "100k", "R", "/Amp/Bias/", {}), ("R7", "100k", "R", "/Amp/Bias/", {}),
        ("TP1", "TP", "TestPoint", "/Amp/", {}),
        ("U2", "LDO", "LDO", "/Power/", {"MPN": "XYZ-LDO"}),
    ]
    nets = {
        "/Amp/IN": [("R1", "1", None), ("TP1", "1", None)],
        "Net-(R1-Pad2)": [("R1", "2", None), ("C1", "1", None), ("U1", "3", "+IN_A")],
        "GND": [("C1", "2", None), ("R2", "2", None), ("R4", "2", None), ("U1", "4", "V-"), ("R7", "2", None),
                ("U2", "2", "GND")],
        "Net-(U1A--IN)": [("R2", "1", None), ("R3", "1", None), ("U1", "2", "-IN_A")],
        "/Amp/OUT1": [("R3", "2", None), ("U1", "1", "OUT_A"), ("U1", "5", "+IN_B")],
        "Net-(U1B--IN)": [("R4", "1", None), ("R5", "1", None), ("U1", "6", "-IN_B")],
        "OUT2": [("R5", "2", None), ("U1", "7", "OUT_B")],
        "+5V": [("U1", "8", "V+"), ("R6", "1", None), ("U2", "3", "OUT")],
        "/Amp/Bias/MID": [("R6", "2", None), ("R7", "1", None)],
        "VIN": [("U2", "1", "IN")],
    }
    if alternate:
        parts.append(("C2", "1n", "C", "/Amp/", {"dnp": None}))
        nets["Net-(R1-Pad2)"].append(("C2", "1", None))
        nets["GND"].append(("C2", "2", None))
    p = tmp / "amp.xml"
    p.write_text(xml(parts, nets, {"/": "1", "/Amp/": "2", "/Amp/Bias/": "3", "/Power/": "4"}))
    return p


AMP_MODELS = """
[models."XYZ-AMP2"]
kind = "opamp"
units = [[3, 2, 8, 4, 1], [5, 6, 8, 4, 7]]
gbw = 10e6
aol_db = 120
"""
