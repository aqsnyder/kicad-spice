"""The schematic sheets a circuit was cut from, as a figure for its record.

kicad-cli plots the sheets to PDF (no drawing sheet, no background) and pypdfium2 renders them; each
page is cropped to its drawing. Both are optional: without kicad-cli (a run from an exported netlist)
or without pypdfium2 (`pip install kicad-spice[sheets]`), the record says why it has no sheet figure.
"""
import tempfile
from pathlib import Path

import numpy as np

from . import netlist as N
from . import plot


class NoSheet(Exception):
    pass


def pages(nl, sheet_names, refs):
    """Page numbers of the sheets the circuit's parts sit on, in page order."""
    names = set(sheet_names) | {nl.parts[r].sheet for r in refs if r in nl.parts}
    nums = {nl.sheets[n] for n in names if n in nl.sheets}
    return sorted(nums, key=lambda p: (len(p), p))


def render(schematic, page_numbers, dpi=170):
    """[(page number, RGB array cropped to the drawing)] for the given pages."""
    try:
        import pypdfium2 as pdfium
    except ImportError:
        raise NoSheet("pypdfium2 is not installed (pip install kicad-spice[sheets])")
    sch = Path(schematic).resolve()
    if sch.suffix != ".kicad_sch" or not sch.exists():
        raise NoSheet("the run was given a netlist, not the schematic")
    out = []
    with tempfile.TemporaryDirectory(dir=sch.parent) as tmp:
        rel = Path(tmp).name + "/sheets.pdf"
        try:
            r = N._kicad_cli(["sch", "export", "pdf", "--exclude-drawing-sheet", "--no-background-color",
                              "--pages", ",".join(page_numbers), "-o", rel, sch.name], sch.parent)
        except RuntimeError as e:
            raise NoSheet(str(e).split(":")[0])
        made = sch.parent / rel
        if r.returncode != 0 or not made.exists():
            raise NoSheet("kicad-cli could not plot the schematic")
        pdf = pdfium.PdfDocument(str(made))
        try:
            for i in range(len(pdf)):
                img = pdf[i].render(scale=dpi / 72).to_numpy()[..., :3]
                ink = np.where(img.min(axis=2) < 235)
                if len(ink[0]):
                    pad = int(0.08 * dpi)
                    y0, y1 = max(ink[0].min() - pad, 0), min(ink[0].max() + pad, img.shape[0])
                    x0, x1 = max(ink[1].min() - pad, 0), min(ink[1].max() + pad, img.shape[1])
                    img = img[y0:y1, x0:x1]
                out.append((page_numbers[i] if i < len(page_numbers) else str(i + 1), img.copy()))
        finally:
            pdf.close()
    return out


@plot._styled
def figure(name, images, sheet_titles, facts, path):
    """The sheets one under another, each at the full figure width, under a kicad-physics header."""
    from matplotlib.backends.backend_agg import FigureCanvasAgg
    from matplotlib.figure import Figure
    width, left, head, gap, title_h = plot.WIDTH, 0.35, 1.1, 0.25, 0.3
    usable = width - 2 * left
    heights = [usable * img.shape[0] / img.shape[1] for _, img in images]
    total = head + sum(h + title_h for h in heights) + gap * (len(images) - 1) + 0.2
    fig = Figure(figsize=(width, total), dpi=150, facecolor=plot.SURFACE)
    FigureCanvasAgg(fig)
    fig.ks_total = total
    y = total - head
    for (page, img), h, t in zip(images, heights, sheet_titles):
        fig.text(left / width, (y - 0.05) / total, t, fontsize=10, color=plot.INK, va="top")
        y -= title_h + h
        ax = fig.add_axes([left / width, y / total, usable / width, h / total])
        ax.imshow(img, interpolation="lanczos")
        ax.set_axis_off()
        y -= gap
    plot._header(fig, name, facts, None, left=left)
    fig.savefig(path, dpi=150, facecolor=plot.SURFACE)
