"""One figure per analysis: Bode plot, waveforms, or noise density."""
import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402
import numpy as np  # noqa: E402

COLORS = ["#2a6fdb", "#d9480f", "#2b8a3e", "#862e9c", "#c92a2a", "#5c940d", "#1098ad", "#495057"]


def _styled(draw):
    def wrapped(*a, **k):
        with plt.rc_context():
            matplotlib.rcdefaults()
            plt.rcParams.update({"font.family": "DejaVu Sans", "font.size": 9, "axes.grid": True,
                                 "grid.color": "#e3e3e3", "axes.edgecolor": "#888", "figure.dpi": 110})
            return draw(*a, **k)
    return wrapped


def _done(fig, path):
    fig.tight_layout()
    fig.savefig(path, dpi=130)
    plt.close(fig)


@_styled
def ac(res, marks, path, title):
    fig, (a1, a2) = plt.subplots(2, 1, figsize=(8, 5.6), sharex=True, height_ratios=[3, 2])
    for i, (p, y) in enumerate(res.y.items()):
        c = COLORS[i % len(COLORS)]
        a1.semilogx(res.x, 20 * np.log10(np.maximum(np.abs(y), 1e-30)), color=c, label=p)
        a2.semilogx(res.x, np.degrees(np.unwrap(np.angle(y))), color=c)
    for i, (f, text) in enumerate(sorted(marks)):
        a1.axvline(f, color="#888", lw=0.8, ls="--")
        a1.annotate(text, (f, 1), xycoords=("data", "axes fraction"), xytext=(3, -12 - 12 * i), textcoords="offset points",
                    fontsize=8, color="#555")
    a1.set_ylabel("Gain (dB)")
    a2.set_ylabel("Phase (°)")
    a2.set_xlabel("Frequency (Hz)")
    a1.set_title(title, loc="left", fontsize=10)
    a1.legend(fontsize=8, loc="lower center")
    _done(fig, path)


@_styled
def tran(res, path, title):
    fig, ax = plt.subplots(figsize=(8, 4.2))
    span = res.x[-1] - res.x[0]
    scale, unit = (1e3, "ms") if span < 1 else ((1e6, "µs") if span < 1e-3 else (1, "s"))
    for i, (p, y) in enumerate(res.y.items()):
        ax.plot(res.x * scale, y, color=COLORS[i % len(COLORS)], lw=1, label=p)
    ax.set_xlabel(f"Time ({unit})")
    ax.set_ylabel("Voltage (V)")
    ax.set_title(title, loc="left", fontsize=10)
    ax.legend(fontsize=8)
    _done(fig, path)


@_styled
def noise(res, path, title):
    fig, ax = plt.subplots(figsize=(8, 4.2))
    ax.loglog(res.x, res.y["onoise"], color=COLORS[0], label="at the output")
    ax.loglog(res.x, res.y["inoise"], color=COLORS[1], label="referred to the input")
    ax.set_xlabel("Frequency (Hz)")
    ax.set_ylabel("Noise density (V/√Hz)")
    ax.set_title(title, loc="left", fontsize=10)
    ax.legend(fontsize=8)
    _done(fig, path)
