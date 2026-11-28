"""
    Interactive view of the uplinks and downlinks of a session, from the frame log of a run:
    one row for the gateway and one per device, to zoom and pan through.

        pipenv run python papers/fuota-sequential-sf-2025-lorawan/main.py --nodes 10 --radius 200 --no-fading --max-hours 8 --frame-log
        pipenv run python papers/fuota-sequential-sf-2025-lorawan/timeline.py papers/fuota-sequential-sf-2025-lorawan/data/<run>_frames.csv

    In every row the upper lane is what that radio sent and the lower lane what it received
    whole; the pale band under a device's lower lane is its receiver being on. A frame is far
    shorter than a session, so every frame also gets a tick that keeps its size at any zoom.
    Zoom in to a couple of minutes or less and every frame gets its name. Opens a window, or a page in
    the browser when this Python has no GUI toolkit; `--save <file>` writes the picture instead.
"""
import argparse
from pathlib import Path

import matplotlib
import pandas as pd

SURFACE = "#fcfcfb"
INK = "#1f1f1e"
MUTED = "#6b6a65"
GRID = "#e4e3de"
WINDOW = "#2a78d6"
COLORS = {"up": "#eb6834", "down": "#1baf7a", "fragment": "#7a5ad6"}
LEGEND = {"up": "uplink", "down": "unicast downlink", "fragment": "multicast fragment"}
SENT_LANE, RECEIVED_LANE, LANE_HEIGHT = 0.08, -0.36, 0.28
LABEL_SPAN = 150.0  # seconds in view below which the frames are named
LABEL_LIMIT = 200  # and at most this many of them


def kind(frames: pd.DataFrame) -> pd.Series:
    return frames["direction"].where(frames["frame"] != "fragment", "fragment")


def describe(row) -> str:
    """ The name of a frame as its row shows it. """
    if row.frame == "fragment":
        return f"fragment SF{row.sf:.0f}"
    peer = "" if row.peer == row.device else f" {'from' if row.event == 'rx' else 'to'} {row.peer}"
    return f"{row.frame}{peer}"


class FrameLabels:
    """ Names the frames in view once the view is narrow enough to read them. """

    def __init__(self, ax, frames: pd.DataFrame, rows: dict[str, int]) -> None:
        (self.ax, self.frames, self.rows) = (ax, frames, rows)
        self.texts: list = []
        ax.callbacks.connect("xlim_changed", self.update)
        self.update()

    def update(self, _=None) -> None:
        for text in self.texts:
            text.remove()
        self.texts = []
        (left, right) = self.ax.get_xlim()
        shown = self.frames[(self.frames["end_s"] >= left) & (self.frames["time_s"] <= right)]
        if right - left <= LABEL_SPAN and len(shown) <= LABEL_LIMIT:
            # Frames of one exchange follow each other within a second: their names go on a
            # slant above the lane so that they do not cover each other.
            for row in shown.itertuples():
                lane = SENT_LANE if row.event == "tx" else RECEIVED_LANE
                self.texts.append(self.ax.text(
                    max(row.time_s, left), self.rows[row.device] + lane + LANE_HEIGHT,
                    describe(row), fontsize=7, color=INK, clip_on=True, va="bottom", ha="left",
                    rotation=20, rotation_mode="anchor",
                ))
        self.ax.figure.canvas.draw_idle()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.strip().splitlines()[0])
    parser.add_argument("frames", type=Path, help="the *_frames.csv of a run with --frame-log")
    parser.add_argument("--devices", type=int, default=10, help="show the first this many devices")
    parser.add_argument("--start", type=float, default=None, help="seconds into the run")
    parser.add_argument("--end", type=float, default=None, help="seconds into the run")
    parser.add_argument("--save", type=Path, default=None, help="write a picture instead of opening a window")
    args = parser.parse_args()

    if args.save is not None:
        matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    from matplotlib.patches import Patch
    if args.save is None:
        # A window when this Python has a GUI toolkit, the browser otherwise.
        for backend in ("QtAgg", "TkAgg", "WebAgg"):
            try:
                plt.switch_backend(backend)
                break
            except ImportError:
                continue

    log = pd.read_csv(args.frames, dtype={"device": str, "peer": str})
    names = ["gateway"] + [str(node) for node in range(args.devices)]
    log = log[log["device"].isin(names)]
    start = log["time_s"].min() if args.start is None else args.start
    end = log["end_s"].max() if args.end is None else args.end
    log = log[(log["end_s"] >= start) & (log["time_s"] <= end)]
    rows = {name: len(names) - 1 - row for (row, name) in enumerate(names)}  # the gateway on top
    y = log["device"].map(rows)

    (figure, ax) = plt.subplots(figsize=(14, 1.2 + 0.6 * len(names)), facecolor=SURFACE)
    windows = log[log["event"] == "rx_window"]
    for (row, group) in windows.groupby(y):
        ax.broken_barh(
            list(zip(group["time_s"], group["end_s"] - group["time_s"])),
            (row + RECEIVED_LANE - 0.06, LANE_HEIGHT + 0.12), color=WINDOW, alpha=0.25, linewidth=0,
        )
    frames = log[log["event"].isin(["tx", "rx"])].copy()
    frames["kind"] = kind(frames)
    for ((event, what, row), group) in frames.groupby(["event", "kind", y[frames.index]]):
        bottom = row + (SENT_LANE if event == "tx" else RECEIVED_LANE)
        ax.broken_barh(
            list(zip(group["time_s"], group["end_s"] - group["time_s"])), (bottom, LANE_HEIGHT),
            color=COLORS[what], linewidth=0,
        )
        # A tick per frame, which stays visible when the frame itself is narrower than a pixel.
        ax.plot(
            group["time_s"], [bottom + LANE_HEIGHT / 2] * len(group), linestyle="none",
            marker="|", markersize=9, markeredgewidth=0.8, color=COLORS[what],
        )

    ax.set_yticks([rows[name] for name in names])
    ax.set_yticklabels(["gateway"] + [f"device {name}" for name in names[1:]], color=INK, fontsize=9)
    ax.set_ylim(-0.6, len(names) - 0.1)  # room for the names above the gateway's frames
    for row in range(len(names) - 1):
        ax.axhline(row + 0.5, color=GRID, linewidth=0.8)
    ax.set_xlim(start, end)
    ax.set_xlabel("time into the run (s, and hours)", color=MUTED, fontsize=9)
    ax.xaxis.set_major_formatter(lambda seconds, _: f"{seconds:g}\n{seconds / 3600:.2f} h")
    ax.set_title(
        f"{args.frames.stem}: sent (upper lane) and received (lower lane) per radio",
        loc="left", color=INK, fontsize=10,
    )
    ax.legend(
        handles=[Patch(color=COLORS[what], label=LEGEND[what]) for what in COLORS]
        + [Patch(color=WINDOW, alpha=0.25, label="receiver on")],
        loc="lower left", bbox_to_anchor=(0, 1.04), ncols=4, frameon=False, fontsize=9,
        labelcolor=INK,
    )
    ax.set_facecolor(SURFACE)
    ax.grid(axis="x", color=GRID, linewidth=0.8)
    ax.set_axisbelow(True)
    ax.tick_params(colors=MUTED, labelsize=9, length=0)
    ax.tick_params(axis="y", colors=INK)
    for spine in ax.spines.values():
        spine.set_visible(False)
    figure.tight_layout()
    labels = FrameLabels(ax, frames, rows)  # kept alive for the callbacks

    if args.save is not None:
        figure.savefig(args.save, dpi=150, facecolor=SURFACE)
        print(f"written {args.save}")
    else:
        plt.show()
    del labels


if __name__ == "__main__":
    main()
