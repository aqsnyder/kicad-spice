"""Figures for the study records, drawn the way kicad-physics draws its own.

Every figure has a header: a title, one line of the numbers that matter, and a verdict badge that says
pass or fail in words. Probes take three hues that stay apart for colour-blind readers whichever two sit
side by side (kicad-physics's set); a fourth probe and beyond are grey and named in the legend. Text is
never drawn in a probe's colour, and a limit is drawn with its verdict written beside it.
"""
import functools

import numpy as np

from .values import human

COLOURS = ["#257de0", "#f47230", "#00b894"]
OTHER = "#9c9c9c"
INK, INK2, AXIS, SURFACE, BAND = "#191919", "#666666", "#c2c2c2", "#ffffff", "#eeeeee"
GOOD, CRITICAL = "#0aac23", "#dc3c3d"
WIDTH = 12.8            # inches, as kicad-physics's figures
LEFT, RIGHT, HGAP = 1.0, 0.4, 1.3


def colour(i):
    return COLOURS[i] if i < len(COLOURS) else OTHER


def _styled(draw):
    """Draw with matplotlib's built-in style and the font it ships with, whatever the machine's own
    matplotlib settings are, so a record looks the same wherever it is made."""
    @functools.wraps(draw)
    def wrapper(*args, **kw):
        import matplotlib
        with matplotlib.rc_context():
            matplotlib.rcdefaults()
            matplotlib.rcParams["font.family"] = ["DejaVu Sans"]
            return draw(*args, **kw)
    return wrapper


def _figure(rows, cols=None, head=1.2, foot=0.8, gap=0.6):
    """A figure WIDTH wide: rows of panels, each row `rows[i]` inches tall, split across by the width
    fractions in `cols`. Returns (figure, [axes]) in reading order."""
    from matplotlib.backends.backend_agg import FigureCanvasAgg
    from matplotlib.figure import Figure
    total = head + sum(rows) + gap * (len(rows) - 1) + foot
    fig = Figure(figsize=(WIDTH, total), dpi=150, facecolor=SURFACE)
    FigureCanvasAgg(fig)
    fracs = cols or [1.0]
    usable = WIDTH - LEFT - RIGHT - HGAP * (len(fracs) - 1)
    axes, y = [], total - head
    for h in rows:
        y -= h
        x = LEFT
        for f in fracs:
            axes.append(fig.add_axes([x / WIDTH, y / total, usable * f / WIDTH, h / total]))
            x += usable * f + HGAP
        y -= gap
    fig.ks_total = total
    return fig, axes


def _header(fig, title, facts, verdict, left=LEFT):
    """Title, one line of facts, and a badge: verdict True (pass), False (fail) or None (no limits)."""
    total = fig.ks_total
    top = 1 - 0.3 / total
    fig.text(left / WIDTH, top, title, fontsize=14, fontweight="bold", color=INK, va="top")
    t = fig.text(left / WIDTH, top - 0.45 / total, "     ".join(facts), fontsize=11, color=INK, va="top")
    if verdict is not None:
        fig.canvas.draw()
        x = t.get_window_extent().x1 / fig.dpi / WIDTH + 0.2 / WIDTH
        fig.text(x, top - 0.45 / total, "✓ limits met" if verdict else "✗ limit not met", fontsize=11,
                 fontweight="bold", color=SURFACE, va="top",
                 bbox=dict(boxstyle="round,pad=0.3", fc=GOOD if verdict else CRITICAL, ec="none"))


def _frame(ax, title=None):
    if title:
        ax.set_title(title, fontsize=10, color=INK, loc="left", pad=5)
    ax.tick_params(which="both", colors=INK2, labelsize=8, length=3, width=0.6)
    ax.tick_params(which="minor", length=1.8)
    for s in ax.spines.values():
        s.set_color(AXIS)
        s.set_linewidth(0.6)
    ax.grid(True, color="#ececec", linewidth=0.6)
    ax.set_axisbelow(True)


def _legend(fig, handles, ncol=4):
    if handles:
        fig.legend(handles=handles, loc="lower left", bbox_to_anchor=(LEFT / WIDTH, 0.1 / fig.ks_total),
                   ncol=min(ncol, len(handles)), frameon=False, fontsize=9, labelcolor=INK, handlelength=2.2,
                   columnspacing=2.4)


def _save(fig, path):
    fig.savefig(path, dpi=150, facecolor=SURFACE)


def _verdict(checks):
    judged = [c["passed"] for c in checks if c["passed"] is not None]
    return None if not judged else all(judged)


def _limit_text(c, unit=""):
    lo, hi = c.get("min"), c.get("max")
    u = f" {unit}" if unit else ""
    if lo is not None and hi is not None:
        return f"{lo} to {hi}{u}"
    return f"≥ {lo}{u}" if lo is not None else f"≤ {hi}{u}"


def _mark(ok):
    return "✓" if ok else "✗"


# a check's measure in words, and its unit, for the labels on the figures
_WORDS = {"peak_db": ("peak gain", "dB"), "gain_db": ("gain", "dB"), "peak_hz": ("peak", "Hz"),
          "f_low": ("low corner", "Hz"), "f_high": ("high corner", "Hz"), "max": ("max", "V"), "min": ("min", "V"),
          "final": ("final", "V"), "mean": ("mean", "V"), "rms": ("RMS", "V")}


def _check_label(c):
    word, unit = _WORDS.get(c["measure"], (c["measure"].replace("_", " "), ""))
    return f"{_mark(c['passed'])} {word} {_limit_text(c, unit)}"


def _hz_axis(ax):
    """Label a log frequency axis in plain units (10 Hz, 1 kHz)."""
    from matplotlib.ticker import FuncFormatter, NullFormatter
    ax.xaxis.set_major_formatter(FuncFormatter(lambda v, _: human(v, "Hz")))
    ax.xaxis.set_minor_formatter(NullFormatter())


def _volt_axis(ax):
    """Label a log axis of volts in plain units (200 nV, 1 µV), with the 2 and 5 between decades
    labelled when the axis spans less than three decades."""
    from matplotlib.ticker import FuncFormatter, NullFormatter
    lo, hi = ax.get_ylim()
    ax.yaxis.set_major_formatter(FuncFormatter(lambda v, _: human(v, "V")))
    if hi / lo < 1e3:
        def minor(v, _):
            m = v / 10 ** np.floor(np.log10(v))
            return human(v, "V") if round(m) in (2, 5) and abs(m - round(m)) < 1e-6 else ""
        ax.yaxis.set_minor_formatter(FuncFormatter(minor))
    else:
        ax.yaxis.set_minor_formatter(NullFormatter())


@_styled
def ac(name, x, y, checks, path):
    """Bode plot: gain over phase, the 3 dB band shaded, the peak marked, limits drawn and judged."""
    from matplotlib.lines import Line2D
    from matplotlib.patches import Patch
    fig, (a1, a2) = _figure([3.6, 2.0])
    probes = list(y)
    main = next((c["probe"] for c in checks if "probe" in c), probes[0])
    db = {p: 20 * np.log10(np.maximum(np.abs(v), 1e-30)) for p, v in y.items()}
    k = int(np.argmax(db[main]))
    facts = [f"peak {db[main][k]:.1f} dB at {human(x[k], 'Hz')} (at {main})"]
    lo = next((c["value"] for c in checks if c["measure"] == "f_low" and c.get("probe") == main), None)
    hi = next((c["value"] for c in checks if c["measure"] == "f_high" and c.get("probe") == main), None)
    if lo or hi:
        facts.append(f"3 dB band {human(lo, 'Hz') if lo else 'DC'} to {human(hi, 'Hz') if hi else '–'}")
    for i, p in enumerate(probes):
        a1.semilogx(x, db[p], color=colour(i), lw=1.6, zorder=3)
        a2.semilogx(x, np.degrees(np.unwrap(np.angle(y[p]))), color=colour(i), lw=1.4, zorder=3)
    handles = [Line2D([], [], color=colour(i), lw=2, label=p) for i, p in enumerate(probes)]
    if lo or hi:
        for ax in (a1, a2):
            ax.axvspan(lo or x[0], hi or x[-1], color=BAND, zorder=0)
        handles.append(Patch(color=BAND, label=f"3 dB band at {main}"))
    a1.plot([x[k]], [db[main][k]], "o", ms=5, mfc=SURFACE, mec=INK, zorder=4)
    a1.annotate(f"peak {db[main][k]:.1f} dB", (x[k], db[main][k]), xytext=(6, 6), textcoords="offset points",
                fontsize=8.5, color=INK)
    drawn_limit = False
    for c in checks:
        if c["passed"] is None:
            continue
        tone = GOOD if c["passed"] else CRITICAL
        label = _check_label(c)
        if c["measure"] in ("f_low", "f_high", "peak_hz"):
            for n, bound in enumerate(b for b in ("min", "max") if c.get(b) is not None):
                a1.axvline(c[bound], color=tone, lw=1.1, ls=(0, (4, 3)), zorder=2)
                a1.annotate(label, (c[bound], 0), xycoords=("data", "axes fraction"), xytext=(4, 6 + 13 * n),
                            textcoords="offset points", fontsize=8.5, color=INK)
                drawn_limit = True
        elif c["measure"] in ("gain_db", "peak_db"):
            at = c.get("at", x[k])
            ys = [c[b] for b in ("min", "max") if c.get(b) is not None]
            for v in ys:
                a1.plot([at / 1.4, at * 1.4], [v, v], color=tone, lw=2.4, zorder=4, solid_capstyle="butt")
            a1.annotate(label, (at * 1.45, max(ys)), xytext=(3, 2), textcoords="offset points",
                        fontsize=8.5, color=INK)
            drawn_limit = True
    if drawn_limit:
        handles.append(Line2D([], [], color=GOOD, lw=2.4, label="limit, met"))
        if any(c["passed"] is False for c in checks):
            handles.append(Line2D([], [], color=CRITICAL, lw=2.4, label="limit, not met"))
    _frame(a1, "Gain")
    _frame(a2, "Phase")
    a1.set_ylabel("dB", fontsize=9, color=INK2)
    a2.set_ylabel("degrees", fontsize=9, color=INK2)
    a2.set_xlabel("Frequency", fontsize=9, color=INK2)
    _hz_axis(a2)
    for ax in (a1, a2):
        ax.set_xlim(x[0], x[-1])
    # the gain axis reaches 80 dB below the peak, so a steep roll-off does not squash the passband
    peak = max(float(np.max(d)) for d in db.values())
    floor = min(float(np.min(d)) for d in db.values())
    marks = [c[b] for c in checks if c["measure"] in ("gain_db", "peak_db") for b in ("min", "max")
             if c.get(b) is not None]
    lo_db = min([max(floor, peak - 80), *(m - 5 for m in marks)])
    top_db = max([peak, *marks]) + 10
    a1.set_ylim(10 * np.floor(lo_db / 10), 10 * np.ceil(top_db / 10))
    if floor < peak - 80:
        a1.annotate("the curves go on below", (1, 0), xycoords="axes fraction", xytext=(-4, 4),
                    textcoords="offset points", ha="right", fontsize=8, color=INK2)
    a1.tick_params(labelbottom=False)
    _header(fig, name, facts, _verdict(checks))
    _legend(fig, handles)
    _save(fig, path)


def _time_scale(x):
    span = x[-1] - x[0]
    if span < 1e-3:
        return 1e6, "µs"
    if span < 1:
        return 1e3, "ms"
    return 1, "s"


@_styled
def tran(name, x, y, checks, path):
    """One panel per probe: the waveform, the window its measures look at, limits as lines."""
    from matplotlib.lines import Line2D
    from matplotlib.patches import Patch
    probes = list(y)
    fig, axes = _figure([max(1.6, 4.2 / len(probes))] * len(probes))
    sc, unit = _time_scale(x)
    facts, handles = [], []
    for i, (p, ax) in enumerate(zip(probes, axes)):
        v = y[p]
        ax.plot(x * sc, v, color=colour(i), lw=1.2, zorder=3)
        handles.append(Line2D([], [], color=colour(i), lw=2, label=p))
        mine = [c for c in checks if c.get("probe") == p]
        for a, b in {(c.get("from"), c.get("to")) for c in mine if "from" in c or "to" in c}:
            ax.axvspan((a if a is not None else x[0]) * sc, (b if b is not None else x[-1]) * sc, color=BAND,
                       zorder=0)
        vmin, vmax = float(np.min(v)), float(np.max(v))
        span = max(vmax - vmin, 1e-3 * max(abs(vmax), abs(vmin), 1e-6))
        lo_y, hi_y = vmin - 0.08 * span, vmax + 0.08 * span
        far = []
        for c in mine:
            if c["passed"] is None or c["measure"] not in ("max", "min", "final", "mean", "rms"):
                continue
            tone = GOOD if c["passed"] else CRITICAL
            for bound in ("min", "max"):
                if c.get(bound) is None:
                    continue
                text = _check_label(c)
                if vmin - 3 * span <= c[bound] <= vmax + 3 * span:
                    # near the waveform: draw it as a line and let the axis take it in
                    ax.axhline(c[bound], color=tone, lw=1.1, ls=(0, (4, 3)), zorder=2)
                    ax.annotate(text, (1, c[bound]), xycoords=("axes fraction", "data"), xytext=(-4, 3),
                                textcoords="offset points", ha="right", fontsize=8.5, color=INK)
                    lo_y, hi_y = min(lo_y, c[bound] - 0.08 * span), max(hi_y, c[bound] + 0.08 * span)
                else:
                    # far off: drawing it would flatten the waveform, so name it at the edge it lies past
                    far.append((text + (", above the plot" if c[bound] > vmax else ", below the plot"),
                                c[bound] > vmax, tone))
        ax.set_ylim(lo_y, hi_y)
        for n, (text, above, tone) in enumerate(far):
            ax.annotate(text, (1, 1 if above else 0), xycoords="axes fraction",
                        xytext=(-6, -6 - 13 * n if above else 6 + 13 * n), textcoords="offset points",
                        ha="right", va="top" if above else "bottom", fontsize=8.5, color=tone,
                        bbox=dict(boxstyle="round,pad=0.25", fc=SURFACE, ec="none", alpha=0.85), zorder=5)
        pp = next((c["value"] for c in mine if c["measure"] == "pp" and c.get("value") is not None), None)
        if pp is not None:
            facts.append(f"{p}: {human(pp, 'V')} peak to peak")
        _frame(ax, p)
        ax.set_ylabel("V", fontsize=9, color=INK2)
        ax.set_xlim(x[0] * sc, x[-1] * sc)
        if i < len(probes) - 1:
            ax.tick_params(labelbottom=False)
    axes[-1].set_xlabel(f"Time ({unit})", fontsize=9, color=INK2)
    if any("from" in c or "to" in c for c in checks):
        handles.append(Patch(color=BAND, label="window the measures look at"))
    if any(c["passed"] is not None for c in checks):
        handles.append(Line2D([], [], color=GOOD, lw=1.1, ls=(0, (4, 3)), label="limit"))
    _header(fig, name, facts or [f"{human(x[-1] - x[0], 's')} of time"], _verdict(checks))
    _legend(fig, handles)
    _save(fig, path)


@_styled
def noise(name, x, y, onoise, inoise, parts, checks, path, output, guessed=()):
    """Noise density on the left; on the right, each part's share of the output noise power. Parts in
    `guessed` run on placeholder models and are labelled so."""
    from matplotlib.lines import Line2D
    fig, (ax, bars) = _figure([4.0], cols=[0.58, 0.42])
    ax.loglog(x, y["onoise"], color=COLOURS[0], lw=1.6, zorder=3)
    ax.loglog(x, y["inoise"], color=COLOURS[1], lw=1.6, zorder=3)
    _frame(ax, "Noise density")
    _volt_axis(ax)
    ax.set_ylabel("per √Hz", fontsize=9, color=INK2)
    ax.set_xlabel("Frequency", fontsize=9, color=INK2)
    ax.set_xlim(x[0], x[-1])
    _hz_axis(ax)
    top = [p for p in parts if p[1] > 0][:8]
    if top:
        names = [p + ("\n(placeholder)" if p in guessed else "") for p, _, _ in top][::-1]
        shares = [100 * f for _, _, f in top][::-1]
        ypos = np.arange(len(names))
        bars.barh(ypos, shares, color=[COLOURS[0] if i == len(names) - 1 else OTHER for i in range(len(names))],
                  height=0.6, zorder=3)
        bars.set_yticks(ypos, names)
        bars.set_xlim(0, 135)
        bars.set_xticks([0, 25, 50, 75, 100])
        for yy, s, (_, v, _) in zip(ypos, shares, top[::-1]):
            text = f"{s:.1f} %  ({human(v, 'V')} rms)"
            if s > 60:          # a long bar carries its label inside, so it stays in the panel
                bars.annotate(text, (s, yy), xytext=(-6, 0), textcoords="offset points", ha="right", va="center",
                              fontsize=8.5, color=SURFACE, fontweight="bold")
            else:
                bars.annotate(text, (s, yy), xytext=(4, 0), textcoords="offset points", va="center",
                              fontsize=8.5, color=INK)
        _frame(bars, "Where the output noise comes from")
        bars.set_xlabel("share of the output noise power (%)", fontsize=9, color=INK2)
        bars.grid(False)
    else:
        bars.set_axis_off()
    facts = [f"{human(onoise, 'V')} rms at {output}", f"{human(inoise, 'V')} rms at the input",
             f"over {human(x[0], 'Hz')} to {human(x[-1], 'Hz')}"]
    if top:
        facts.append(f"loudest part {top[0][0]} ({100 * top[0][2]:.1f} % of the power)")
    _header(fig, name, facts, _verdict(checks))
    _legend(fig, [Line2D([], [], color=COLOURS[0], lw=2, label=f"at the output ({output})"),
                  Line2D([], [], color=COLOURS[1], lw=2, label="referred to the input")])
    _save(fig, path)


@_styled
def op(name, voltages, rails, checks, path):
    """Each probed node's DC voltage as a dot on a track from the lowest to the highest rail, with the
    rails drawn and any limit as a band, so a bias point near a rail stands out at once."""
    from matplotlib.lines import Line2D
    probes = list(voltages)
    fig, (ax,) = _figure([max(1.4, 0.45 * len(probes) + 0.5)])
    top = max([0.0, *rails.values(), *voltages.values()]) or 1.0
    bottom = min([0.0, *rails.values(), *voltages.values()])
    ypos = np.arange(len(probes))[::-1]
    for yy, p in zip(ypos, probes):
        ax.plot([bottom, top], [yy, yy], color="#ececec", lw=6, solid_capstyle="round", zorder=1)
        for c in checks:
            if c.get("probe") == p and c["passed"] is not None:
                ax.plot([c.get("min", bottom), c.get("max", top)], [yy, yy], color=GOOD if c["passed"] else CRITICAL,
                        lw=6, alpha=0.35, solid_capstyle="butt", zorder=2)
        v = voltages[p]
        ax.plot([v], [yy], "o", ms=8, mfc=COLOURS[0], mec=SURFACE, zorder=4)
        edge = 0.04 * (top - bottom)
        side = "left" if v - bottom < edge else ("right" if top - v < edge else "center")
        ax.annotate(human(v, "V"), (v, yy), xytext={"left": (8, 4), "right": (-8, 4), "center": (0, 7)}[side],
                    textcoords="offset points", ha=side, fontsize=8.5, color=INK)
    for net, v in rails.items():
        ax.axvline(v, color=INK2, lw=0.9, ls=(0, (4, 3)), zorder=0)
        ax.annotate(net, (v, 1), xycoords=("data", "axes fraction"), xytext=(3, -12), textcoords="offset points",
                    fontsize=8.5, color=INK2)
    ax.set_yticks(ypos, probes)
    ax.set_ylim(-0.7, len(probes) - 0.2)
    pad = 0.04 * (top - bottom)
    ax.set_xlim(bottom - pad, top + pad)
    _frame(ax, None)
    ax.grid(False)
    ax.set_xlabel("Volts", fontsize=9, color=INK2)
    handles = [Line2D([], [], marker="o", ls="", mfc=COLOURS[0], mec=SURFACE, ms=8, label="DC voltage"),
               Line2D([], [], color=INK2, lw=0.9, ls=(0, (4, 3)), label="net held by a source")]
    if any(c["passed"] is not None for c in checks):
        handles.append(Line2D([], [], color=GOOD, lw=6, alpha=0.35, label="allowed range"))
    facts = [f"{len(probes)} nodes"]
    if rails:
        facts.append("held: " + ", ".join(f"{k} {human(v, 'V')}" for k, v in rails.items()))
    _header(fig, name, facts, _verdict(checks))
    _legend(fig, handles)
    _save(fig, path)
