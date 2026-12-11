"""Diagnostic figures for the simulator (requires matplotlib).

Colours follow a validated, colour-blind-safe reference palette: one blue ramp
for magnitude (spectrogram), blue for the single data series, and reserved status
colours (always paired with a text label) for frame outcomes.
"""

from __future__ import annotations

from pathlib import Path

import numpy as np
from scipy.signal import butter, sosfilt, spectrogram

from .config import ModemConfig
from .receiver_engine import EventKind
from .simulation import ScenarioResult, TrialResult
from .sync import ChirpDetector

# Palette (light mode)
SURFACE = "#ffffff"
TEXT = "#191919"
TEXT_2 = "#666666"
GRID = "#e6e6e6"
SERIES = "#257de0"
GOOD = "#0aac23"
SERIOUS = "#f18a59"
CRITICAL = "#dc3c3d"
BLUE_RAMP = ["#ffffff", "#cce3fd", "#9dc8f7", "#6aabf1", "#338ced", "#2370cd", "#1757ac", "#0e3d7e"]

STATUS = {
    EventKind.PACKET: (GOOD, "✓ packet OK"),
    EventKind.CRC_ERROR: (CRITICAL, "✗ CRC error"),
    EventKind.SYNC_FAILED: (SERIOUS, "! no sync word"),
    EventKind.HEADER_ERROR: (SERIOUS, "! bad header"),
}


def _plt():
    try:
        import matplotlib

        matplotlib.use("Agg")
        import matplotlib.pyplot as plt
    except ImportError as exc:
        raise SystemExit("plots need matplotlib: pip install matplotlib") from exc
    plt.rcParams.update({
        "font.size": 9, "text.color": TEXT, "axes.labelcolor": TEXT_2, "axes.edgecolor": GRID,
        "xtick.color": TEXT_2, "ytick.color": TEXT_2, "axes.titlecolor": TEXT,
        "axes.titlesize": 10, "axes.titleweight": "bold", "axes.titlelocation": "left",
        "figure.facecolor": SURFACE, "axes.facecolor": SURFACE,
        "axes.spines.top": False, "axes.spines.right": False,
        "axes.grid": True, "grid.color": GRID, "grid.linewidth": 0.6,
    })
    return plt


def plot_trial(cfg: ModemConfig, trial: TrialResult, path: Path, title: str) -> None:
    """Three stacked views of one simulated transfer, sharing the time axis."""
    if trial.rx is None:
        raise ValueError("trial was run without keep_audio")
    plt = _plt()
    from matplotlib.colors import LinearSegmentedColormap

    fs = cfg.sample_rate
    rx = trial.rx.astype(np.float64)
    fig, axes = plt.subplots(3, 1, figsize=(11, 8.5), sharex=True,
                             gridspec_kw={"height_ratios": [1.3, 1, 1]})
    verdict = "✓ data delivered byte-for-byte" if trial.exact else "✗ data NOT delivered"
    fig.suptitle(f"SIMULATED transfer · {verdict}", x=0.01, y=0.995, ha="left",
                 fontsize=12, fontweight="bold", color=GOOD if trial.exact else CRITICAL)
    fig.text(0.01, 0.962, title, ha="left", fontsize=10, color=TEXT_2)

    # 1. What the microphone hears.
    ax = axes[0]
    f, t, sxx = spectrogram(rx, fs, nperseg=1024, noverlap=768)
    keep = f <= max(cfg.band[1] + 1000, 4000)
    db = 10 * np.log10(sxx[keep] + 1e-14)
    vmax = np.percentile(db, 99.5)
    cmap = LinearSegmentedColormap.from_list("blue_ramp", BLUE_RAMP)
    ax.pcolormesh(t, f[keep], db, shading="auto", cmap=cmap, vmin=vmax - 60, vmax=vmax, rasterized=True)
    ax.grid(False)
    ax.set_ylabel("Frequency (Hz)")
    ax.set_title("Received audio (spectrogram): chirp sweeps, then data tones")
    for i, tone in enumerate(cfg.tones):
        ax.annotate(f"tone {i}: {tone:g} Hz", xy=(1.0, tone), xycoords=("axes fraction", "data"),
                    xytext=(4, 0), textcoords="offset points", va="center", fontsize=8, color=TEXT_2)

    # 2. Preamble detector output.
    ax = axes[1]
    lo, hi = cfg.band
    sos = butter(4, [lo - cfg.bandpass_margin, hi + cfg.bandpass_margin], "bandpass", fs=fs, output="sos")
    ncc = ChirpDetector(cfg).correlate(sosfilt(sos, rx))
    step = int(0.005 * fs)  # max-pool to 5 ms so narrow peaks survive plotting
    pooled = ncc[: len(ncc) // step * step].reshape(-1, step).max(axis=1)
    ax.plot(np.arange(len(pooled)) * step / fs, pooled, color=SERIES, linewidth=1.5)
    ax.axhline(cfg.detection_threshold, color=TEXT_2, linewidth=1, linestyle=(0, (4, 3)))
    ax.annotate("detection threshold", xy=(0.0, cfg.detection_threshold), xycoords=("axes fraction", "data"),
                xytext=(4, 3), textcoords="offset points", fontsize=8, color=TEXT_2)
    for ev in trial.events:
        if ev.kind in STATUS:
            color, label = STATUS[ev.kind]
            ax.plot([ev.time], [ev.chirp_score], "o", markersize=8, color=color,
                    markeredgecolor=SURFACE, markeredgewidth=1.5, zorder=3)
            seq = f" #{ev.packet.seq}" if ev.packet else ""
            ax.annotate(label + seq, xy=(ev.time, ev.chirp_score), xytext=(6, 4),
                        textcoords="offset points", fontsize=8, color=TEXT)
    ax.set_ylim(0, 1.15)
    ax.set_ylabel("Chirp match (0-1)")
    ax.set_title("Preamble detector: one peak per frame")

    # 3. Per-symbol decision confidence.
    ax = axes[2]
    sps = cfg.symbol_duration
    labelled = set()
    for ev in trial.events:
        if ev.confidences is None:
            continue
        color, label = STATUS[ev.kind]
        times = ev.data_time + (np.arange(len(ev.confidences)) + 0.5) * sps
        ax.plot(times, ev.confidences, color=color, linewidth=1.0,
                label=None if label in labelled else label.split(" ", 1)[1])
        labelled.add(label)
    ax.set_ylim(0, 1.05)
    ax.set_ylabel("Confidence (0-1)")
    ax.set_xlabel("Time (s)")
    ax.set_title("Per-symbol confidence: 1 = unambiguous tone, 0 = coin toss")
    if labelled:
        ax.legend(loc="lower right", frameon=False, fontsize=8)

    fig.tight_layout(rect=(0, 0, 0.97, 0.95))
    fig.savefig(path, dpi=130)
    plt.close(fig)


def plot_sweep(points: list[tuple[float, ScenarioResult]], path: Path, title: str) -> None:
    plt = _plt()
    snrs = [s for s, _ in points]
    rates = [100 * r.successes / len(r.trials) for _, r in points]
    fig, ax = plt.subplots(figsize=(8, 4.2))
    ax.plot(snrs, rates, color=SERIES, linewidth=1.5, marker="o", markersize=7,
            markeredgecolor=SURFACE, markeredgewidth=1.5)
    for s, r in zip(snrs, rates):
        on_slope = 0 < r < 100  # keep the label off the line where it rises/falls
        ax.annotate(f"{r:.0f}%", xy=(s, r), xytext=(8, 2) if on_slope else (0, 7), textcoords="offset points",
                    ha="left" if on_slope else "center", fontsize=8, color=TEXT_2)
    ax.set_xlabel("Signal-to-noise ratio at the microphone (dB)")
    ax.set_ylabel("Transfers delivered exactly (%)")
    ax.set_ylim(-5, 112)
    ax.invert_xaxis()  # left = clean, right = noisy
    ax.set_title(f"SIMULATED: {title}")
    fig.tight_layout()
    fig.savefig(path, dpi=130)
    plt.close(fig)
