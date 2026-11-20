"""
    Interactive view of what the radio of one sensor and of the gateway did, from the radio logs
    of a run: off, receiving or transmitting over time, to zoom and pan through.

        pipenv run python examples/ews_fuota/radio_states.py <run directory> --sensor 1 --end 3600

    The line is the state of the radio. A sensor's log does not tell standby from off, so both
    are "off" here; its clear channel assessments count as receiving. The gateway listens
    whenever it does not transmit. The green bars are the frames a device actually received,
    inside the time its receiver was on. Zoom in to a minute or less and every frame gets its
    name and channel. Opens a window, or a page in the browser when this Python has no GUI toolkit;
    `--save <file>` writes the picture instead.
"""
import argparse
from pathlib import Path

import matplotlib
import pandas as pd

OFF, RX, TX = 0, 1, 2
SURFACE = "#fcfcfb"
INK = "#1f1f1e"
MUTED = "#6b6a65"
GRID = "#e4e3de"
STATE = "#2a78d6"
RECEIVED = "#1baf7a"
SENT = "#eb6834"
LABEL_SPAN = 60.0  # seconds in view below which the frames are named
LABEL_LIMIT = 150  # and at most this many of them


def load(run: Path, device: str, start: float, end: float) -> pd.DataFrame:
    log = pd.read_csv(run / "radio_log" / f"{device}.csv")
    log = log[(log["end_s"] >= start) & (log["time_s"] <= end)]
    return log.sort_values("time_s").reset_index(drop=True)


def states(log: pd.DataFrame, resting: int, start: float, end: float) -> tuple[list[float], list[int]]:
    """ The radio state as a step function: `resting` except where the log says otherwise. """
    (times, levels) = ([start], [resting])
    for row in log.itertuples():
        if row.event == "tx":
            level = TX
        elif row.event in ("rx_window", "cca"):
            level = RX
        else:
            continue  # a received frame lies inside a window, or inside the gateway's listening
        times += [max(row.time_s, start), min(row.end_s, end)]
        levels += [level, resting]
    return (times + [end], levels + [resting])


def draw(ax, log: pd.DataFrame, resting: int, start: float, end: float, title: str) -> None:
    (times, levels) = states(log, resting, start, end)
    ax.step(times, levels, where="post", color=STATE, linewidth=1.2)
    ax.fill_between(times, levels, step="post", color=STATE, alpha=0.15, linewidth=0)
    for (event, color, bottom) in [("rx", RECEIVED, RX + 0.08), ("tx", SENT, TX + 0.08)]:
        frames = log[log["event"] == event]
        ax.broken_barh(
            list(zip(frames["time_s"], frames["end_s"] - frames["time_s"])), (bottom, 0.14),
            color=color, linewidth=0,
        )
    ax.set_yticks([OFF, RX, TX])
    ax.set_yticklabels(["off", "RX", "TX"], color=INK)
    ax.set_ylim(-0.2, 3.6)
    ax.set_title(title, loc="left", color=INK, fontsize=10)
    ax.set_facecolor(SURFACE)
    ax.grid(axis="x", color=GRID, linewidth=0.8)
    ax.set_axisbelow(True)
    ax.tick_params(colors=MUTED, labelsize=9)
    for spine in ax.spines.values():
        spine.set_visible(False)


class FrameLabels:
    """ Names the frames in view once the view is narrow enough to read them. """

    def __init__(self, axes_and_logs: list) -> None:
        self.axes_and_logs = axes_and_logs
        self.texts: list = []
        for (ax, _) in axes_and_logs:
            ax.callbacks.connect("xlim_changed", self.update)
        self.update()

    def update(self, _=None) -> None:
        for text in self.texts:
            text.remove()
        self.texts = []
        for (ax, log) in self.axes_and_logs:
            (left, right) = ax.get_xlim()
            if right - left > LABEL_SPAN:
                continue
            frames = log[log["event"].isin(["tx", "rx"]) & (log["end_s"] >= left) & (log["time_s"] <= right)]
            if len(frames) > LABEL_LIMIT:
                continue
            for row in frames.itertuples():
                sent = row.event == "tx"
                self.texts.append(ax.text(
                    max(row.time_s, left), (TX if sent else RX) + 0.27,
                    f"{row.frame} {row.channel_mhz:g}", rotation=35, fontsize=7,
                    color=SENT if sent else RECEIVED, clip_on=True, va="bottom", ha="left",
                ))
        self.axes_and_logs[0][0].figure.canvas.draw_idle()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.strip().splitlines()[0])
    parser.add_argument("run", type=Path, help="run directory, the one that holds radio_log/")
    parser.add_argument("--sensor", type=int, default=1, help="net ID of the sensor to show")
    parser.add_argument("--start", type=float, default=0.0, help="seconds into the run")
    parser.add_argument("--end", type=float, default=3600.0, help="seconds into the run")
    parser.add_argument("--save", type=Path, default=None, help="write a picture instead of opening a window")
    args = parser.parse_args()

    if args.save is not None:
        matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    if args.save is None:
        # A window when this Python has a GUI toolkit, the browser otherwise.
        for backend in ("QtAgg", "TkAgg", "WebAgg"):
            try:
                plt.switch_backend(backend)
                break
            except ImportError:
                continue

    sensor = f"sensor_{args.sensor:02d}"
    sensor_log = load(args.run, sensor, args.start, args.end)
    gateway_log = load(args.run, "gateway", args.start, args.end)

    (figure, (top, bottom)) = plt.subplots(2, 1, figsize=(13, 6), sharex=True, facecolor=SURFACE)
    draw(top, sensor_log, OFF, args.start, args.end, f"{sensor}: radio state, frames sent (orange) and received (green)")
    draw(bottom, gateway_log, RX, args.start, args.end, "gateway: radio state, frames sent (orange) and received (green), all sensors")
    bottom.set_xlabel("time into the run (s)", color=MUTED, fontsize=9)
    bottom.set_xlim(args.start, args.end)
    figure.tight_layout()
    labels = FrameLabels([(top, sensor_log), (bottom, gateway_log)])  # kept alive for the callbacks

    if args.save is not None:
        figure.savefig(args.save, dpi=150, facecolor=SURFACE)
        print(f"written {args.save}")
    else:
        plt.show()
    del labels


if __name__ == "__main__":
    main()
