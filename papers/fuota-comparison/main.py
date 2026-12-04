"""
    Runs every FUOTA protocol in the repository on one and the same deployment and compares what
    an update costs a device.

        pipenv run python papers/fuota-comparison/main.py --nodes 10 --radius 400 --firmware-kb 100

    One layout file is written and handed to every protocol, each protocol runs in a process of
    its own (a process can only hold one simulation), and the cost of the update is worked out
    for every device with the same energy model (`simulator/lora/radio_usage.py`). That is one
    campaign; `--seeds 1-100` runs a hundred of them, each with a deployment of its own. Results
    go to `data/<scenario>/seed<n>/`, and what `data/<scenario>/` itself holds is worked out from
    every campaign found there, so seeds can be added in later runs. Run from the repository
    root; see README.md.
"""
import argparse
import math
import os
import random
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path

sys.path.append(".")  # the simulator package, when running from the repository root

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import pandas as pd
from scipy import stats

from simulator.layout import uniform_disc, write_layout

ROOT = Path(os.path.dirname(os.path.abspath(__file__))).parent.parent
HERE = Path(os.path.dirname(os.path.abspath(__file__)))

SURFACE = "#fcfcfb"
INK = "#1f1f1e"
MUTED = "#6b6a65"
GRID = "#e4e3de"
SERIES = "#2a78d6"

FREE_SPACE_LOSS_1M = 31.22  # dB at 868 MHz, the reference loss of the log-distance model


@dataclass
class Variant:
    """ One protocol configuration: how to run it and where it leaves its row per device. """
    name: str
    label: str
    script: str
    arguments: list[str]
    nodes_csv: str  # glob pattern inside the variant's output directory
    completed_column: str  # seconds from the start of the campaign to the device's update
    exit_codes: tuple[int, ...] = (0,)  # with which the run counts as a result


def variants(args: argparse.Namespace, seed: int, layout: Path, out: Path) -> list[Variant]:
    firmware = int(args.firmware_kb * 1000)
    duty_percent = str(args.duty_cycle)
    duty_fraction = str(args.duty_cycle / 100)
    exponent = str(args.exponent)
    # The same loss for every protocol: applied by the radio channel, to every frame.
    loss = [
        "--frame-loss", str(args.loss), "--shadowing", str(args.shadowing),
        "--sensitivity", str(args.sensitivity),
    ]
    # EWS updates a few sensors per hour and tries again an hour later when a transfer fails,
    # so it needs room for the retries once frames get lost.
    lossy = args.loss or args.shadowing
    ews_hours = (1 if not lossy else 3) * math.ceil(args.nodes / args.ews_updates_per_hour) + 2

    def ews(name: str, label: str, burst: int | None) -> Variant:
        directory = out / name
        burst_arguments = ["--burst-packets", str(burst)] if burst else []
        return Variant(
            name, label, "examples/ews_fuota/main.py",
            [
                "--layout-file", str(layout), "--exponent", exponent,
                "--image-bytes", str(firmware), "--hours", str(ews_hours),
                "--seed", str(seed), "--out", str(directory),
                "--sensor-tx-power", str(args.ews_tx_power),
                "--ping-interval", str(args.uplink_interval),
                "--updates-per-interval", str(args.ews_updates_per_hour),
            ] + loss + burst_arguments,
            "sensors.csv", "completed_at_s",
        )

    def lorawan(name: str, label: str, extra: list[str]) -> Variant:
        directory = out / name
        return Variant(
            name, label, "examples/lorawan_fuota/main.py",
            [
                "--layout-file", str(layout), "--exponent", exponent,
                "--image-size", str(firmware), "--duty-cycle", duty_fraction,
                "--uplink-interval", str(args.uplink_interval), "--seed", str(seed),
                "--nodes-csv", str(directory / "nodes.csv"), "--log-level", "WARNING",
                "--setup-attempts", str(args.lorawan_setup_attempts),
            ] + loss + extra,
            "nodes.csv", "completed_at_s",
            # The example exits with 1 when its campaign did not complete, which is a result.
            exit_codes=(0, 1),
        )

    def malumbres(name: str, label: str, method: str) -> Variant:
        return Variant(
            name, label, "papers/fuota-unicast-broadcast-2024/main.py",
            [
                "--method", method, "--layout-file", str(layout), "--exponent", exponent,
                "--no-fading", "--per-device-duty-cycle", "--duty-cycle", duty_percent,
                "--firmware-kb", str(args.firmware_kb), "--seed", str(seed),
                "--uplink-interval", str(args.uplink_interval),
                "--output-dir", str(out / name),
            ] + loss,
            "*_nodes.csv", "cmp_time_s",
        )

    # The rateless code needs a few fragments more than the image has: one pass over the image
    # at the first spreading factor with a tenth to spare.
    fragment_size = 250
    per_sf = math.ceil(1.1 * firmware / fragment_size)
    def sequential(name: str, label: str, extra: list[str]) -> Variant:
        assert firmware % fragment_size == 0, "The sequential SF scheme needs whole 250 B fragments"
        return Variant(name, label, "papers/fuota-sequential-sf-2025/main.py", [
            *sequential_arguments, "--output-dir", str(out / name), *loss, *extra,
        ], "*_nodes.csv", "cmp_time_s")

    sequential_arguments = [
            "--scheme", "proposed", "-L", "7", "-M", "12", "-w", str(per_sf),
            "--layout-file", str(layout), "--firmware-kb", str(args.firmware_kb),
            "--fragment-size", str(fragment_size), "--exponent", exponent,
            "--reference-loss", str(FREE_SPACE_LOSS_1M), "--no-fading",
            "--interference", "none", "--duty-cycle", duty_percent, "--seed", str(seed),
    ]

    def sequential_lorawan(name: str, label: str, last_sf: int, extra: list[str]) -> Variant:
        # The same scheme as a campaign on the LoRaWAN stack. Its fragments have to fit a
        # frame of the last spreading factor of the ladder, and its setup is paced by the
        # devices' uplinks like that of LoRaWAN FUOTA.
        return Variant(name, label, "papers/fuota-sequential-sf-2025-lorawan/main.py", [
            "-L", "7", "-M", str(last_sf), "--layout-file", str(layout),
            "--firmware-kb", str(args.firmware_kb), "--exponent", exponent,
            "--reference-loss", str(FREE_SPACE_LOSS_1M), "--no-fading",
            "--duty-cycle", duty_percent, "--uplink-interval", str(args.uplink_interval),
            "--setup-attempts", str(args.lorawan_setup_attempts),
            "--max-hours", str(args.sequential_max_hours), "--seed", str(seed),
            "--output-dir", str(out / name), *loss, *extra,
        ], "*_nodes.csv", "completed_at")

    return [
        # The firmware's own burst of 2 fragments (as many as fit in 1 s) is left out: only the
        # burst of 12 is compared.
        # ews("ews_burst2", "EWS, 2 fragments per burst", None),
        ews("ews_burst12", "EWS, 12 fragments per burst", 12),
        lorawan("lorawan_class_b", "LoRaWAN FUOTA, Class B", [
            "--class-b", "--class-b-periodicity", str(args.class_b_periodicity),
            "--class-b-unicast-slots", str(args.class_b_unicast_slots),
        ]),
        lorawan("lorawan_class_c", "LoRaWAN FUOTA, Class C", []),
        # The scheme on bare radios, as the paper models it: no protocol around the frames, a
        # frame larger than LoRaWAN allows and no traffic of the devices' own. Not a fair
        # comparison with the others, which is what the variants on LoRaWAN are for.
        # sequential("sequential_sf", "Sequential SF multicast (Borkotoky)", []),
        # sequential("sequential_sf_always_on", "Sequential SF, receiver always on",
        #            ["--listen-always"]),
        # The paper's ladder up to SF12 limits a fragment to 48 B; only the ladder that stops at
        # SF8 is compared.
        # sequential_lorawan("sequential_sf_lorawan", "Sequential SF on LoRaWAN, SF7-12", 12, []),
        sequential_lorawan("sequential_sf_lorawan_sf7_8", "Sequential SF on LoRaWAN, SF7-8", 8, []),
        # sequential_lorawan("sequential_sf_lorawan_class_c", "Sequential SF on LoRaWAN, SF7-12, Class C",
        #                    12, ["--listen", "continuous"]),
        malumbres("broadcast_unicast", "Broadcast + unicast (Malumbres)", "broadcast_unicast"),
        malumbres("broadcast_only", "Broadcast only (Malumbres)", "broadcast_only"),
    ]


def run(variant: Variant, out: Path) -> pd.DataFrame:
    directory = out / variant.name
    directory.mkdir(parents=True, exist_ok=True)
    # Whatever an earlier run left behind must not pass for the result of this one.
    for stale in directory.glob(variant.nodes_csv):
        stale.unlink()
    started = time.time()
    with open(directory / "output.log", "w") as log:
        process = subprocess.run(
            [sys.executable, variant.script] + variant.arguments, cwd=ROOT,
            stdout=log, stderr=subprocess.STDOUT,
        )
    log_file = directory / "output.log"
    if process.returncode not in variant.exit_codes:
        raise RuntimeError(f"{variant.name} failed with exit code {process.returncode}, see {log_file}")
    files = sorted(directory.glob(variant.nodes_csv))
    if len(files) != 1:
        raise RuntimeError(f"{variant.name} left {len(files)} result files instead of one, see {log_file}")
    nodes = pd.read_csv(files[0])
    columns = [column for column in nodes.columns if column.startswith("cmp_")]
    result = nodes[["distance"] + columns].copy()
    result.insert(0, "protocol", variant.name)
    result.insert(1, "label", variant.label)
    result["completed_at_s"] = nodes[variant.completed_column].where(nodes["cmp_updated"])
    print(f"  {out.name}, {variant.label}: {time.time() - started:.0f} s", flush=True)
    return result


def summarise(nodes: pd.DataFrame) -> pd.DataFrame:
    rows = []
    for ((protocol, label), group) in nodes.groupby(["protocol", "label"], sort=False):
        rows.append({
            "protocol": protocol,
            "label": label,
            "devices": len(group),
            "updated": int(group["cmp_updated"].sum()),
            "energy_mean_j": group["cmp_total_j"].mean(),
            "energy_min_j": group["cmp_total_j"].min(),
            "energy_worst_j": group["cmp_total_j"].max(),
            "tx_j": group["cmp_tx_j"].mean(),
            "rx_j": group["cmp_rx_j"].mean(),
            "mcu_j": group["cmp_mcu_j"].mean(),
            "sleep_j": group["cmp_sleep_j"].mean(),
            "radio_startup_j": group["cmp_radio_startup_j"].mean(),
            "radio_startups": group["cmp_radio_startups"].mean(),
            "tx_s": group["cmp_tx_s"].mean(),
            "rx_s": group["cmp_rx_s"].mean(),
            "device_time_h": group["cmp_time_s"].mean() / 3600,
            "fleet_time_h": group["completed_at_s"].max() / 3600,
        })
    return pd.DataFrame(rows)


def aggregate(campaigns: pd.DataFrame) -> pd.DataFrame:
    """
        One row per protocol from one row per protocol and campaign. A campaign is one sample:
        the devices within it share a deployment and a gateway, so the confidence intervals are
        those of the mean over the campaigns (Student's t, 95%), and there is none for one.
    """
    rows = []
    for ((protocol, label), group) in campaigns.groupby(["protocol", "label"], sort=False):
        def interval(column: str) -> float:
            values = group[column].dropna()
            if len(values) < 2:
                return float("nan")
            return stats.t.ppf(0.975, len(values) - 1) * values.std(ddof=1) / math.sqrt(len(values))

        row = {
            "protocol": protocol,
            "label": label,
            "campaigns": len(group),
            "devices": int(group["devices"].sum()),
            "updated": int(group["updated"].sum()),
            "energy_mean_j": group["energy_mean_j"].mean(),
            "energy_ci_j": interval("energy_mean_j"),
            "energy_min_j": group["energy_min_j"].min(),
            "energy_worst_j": group["energy_worst_j"].max(),
        }
        for column in ["tx_j", "rx_j", "mcu_j", "sleep_j", "radio_startup_j", "radio_startups",
                       "tx_s", "rx_s", "device_time_h"]:
            row[column] = group[column].mean()
        # A campaign that updated no device has no fleet time and is left out of these.
        row["fleet_time_h"] = group["fleet_time_h"].mean()
        row["fleet_time_ci_h"] = interval("fleet_time_h")
        row["fleet_time_min_h"] = group["fleet_time_h"].min()
        row["fleet_time_max_h"] = group["fleet_time_h"].max()
        rows.append(row)
    return pd.DataFrame(rows)


def number(value: float, interval: float = float("nan")) -> str:
    decimals = 0 if value >= 100 else 1 if value >= 10 else 2
    if math.isnan(interval):
        return f"{value:.{decimals}f}"
    return f"{value:.{decimals}f} ± {interval:.{decimals}f}"


def plot(summary: pd.DataFrame, path: Path, subtitle: str) -> None:
    summary = summary.sort_values("energy_mean_j", ascending=False).reset_index(drop=True)
    rows = range(len(summary))
    (figure, (energy, duration)) = plt.subplots(
        1, 2, figsize=(11, 1.6 + 0.5 * len(summary)), facecolor=SURFACE, sharey=True,
        gridspec_kw={"width_ratios": [3, 2]},
    )

    # Energy spans two orders of magnitude, hence dots on a logarithmic axis instead of bars.
    # A confidence interval would vanish behind its dot there, so it is in the label and the
    # line is the range of the devices.
    energy.hlines(rows, summary["energy_min_j"], summary["energy_worst_j"], color=SERIES, linewidth=2)
    energy.plot(
        summary["energy_mean_j"], rows, "o", color=SERIES, markersize=8,
        markeredgecolor=SURFACE, markeredgewidth=1.5,
    )
    energy.set_xscale("log")
    for row in summary.itertuples():
        energy.annotate(
            f"{number(row.energy_mean_j, row.energy_ci_j)} J", (row.energy_worst_j, row.Index),
            xytext=(9, 0), textcoords="offset points", va="center", fontsize=9, color=INK,
        )
    (low, high) = (summary["energy_min_j"].min(), summary["energy_worst_j"].max())
    energy.set_xlim(low / 1.6, high * 4.5)
    energy.set_xlabel("energy per device for one update (J, logarithmic)", color=MUTED, fontsize=9)
    energy.set_yticks(list(rows))
    energy.set_yticklabels(summary["label"], color=INK, fontsize=9)
    energy.set_ylim(len(summary) - 0.5, -0.5)

    duration.hlines(rows, summary["fleet_time_min_h"], summary["fleet_time_max_h"], color=SERIES, linewidth=2)
    duration.plot(
        summary["fleet_time_h"], rows, "o", color=SERIES, markersize=8,
        markeredgecolor=SURFACE, markeredgewidth=1.5,
    )
    for row in summary.itertuples():
        if row.updated == 0:
            duration.annotate("no device updated", (0, row.Index), xytext=(9, 0),
                              textcoords="offset points", va="center", fontsize=9, color=INK)
            continue
        if row.updated == row.devices:
            share = ""
        elif row.campaigns == 1:
            share = f" ({row.updated}/{row.devices} updated)"
        else:
            share = f" ({row.updated / row.devices:.1%} of devices updated)"
        duration.annotate(
            f"{number(row.fleet_time_h, row.fleet_time_ci_h)} h" + share,
            (row.fleet_time_max_h, row.Index), xytext=(9, 0), textcoords="offset points",
            va="center", fontsize=9, color=INK,
        )
    # A protocol that updated no device has no fleet time, and when none did there is no axis.
    longest = summary["fleet_time_max_h"].max()
    duration.set_xlim(0, longest * 1.45 if longest > 0 else 1.0)
    duration.set_xlabel("time until the last device is updated (h)", color=MUTED, fontsize=9)

    for ax in (energy, duration):
        ax.tick_params(colors=MUTED, length=0, labelsize=9)
        ax.tick_params(axis="y", colors=INK)
        ax.grid(axis="x", color=GRID, linewidth=0.8)
        ax.set_axisbelow(True)
        ax.set_facecolor(SURFACE)
        for spine in ax.spines.values():
            spine.set_visible(False)
    figure.suptitle(
        "One firmware update on the same deployment, by protocol", x=0.012, ha="left",
        color=INK, fontsize=12,
    )
    figure.text(0.012, 0.9, subtitle, color=MUTED, fontsize=9, va="top")
    figure.tight_layout(rect=(0, 0, 1, 0.88))
    figure.savefig(path, dpi=150, facecolor=SURFACE)
    plt.close(figure)


def seed_list(tokens: list[str]) -> list[int]:
    """ `1 2 5` or `1-100`, or both. """
    seeds: set[int] = set()
    for token in tokens:
        (first, _, last) = token.partition("-")
        seeds.update(range(int(first), int(last or first) + 1))
    return sorted(seeds)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.strip().splitlines()[0])
    parser.add_argument("--nodes", type=int, default=10)
    parser.add_argument("--radius", type=float, default=400.0, help="nodes are spread within this many meters")
    parser.add_argument("--firmware-kb", type=float, default=100.0, help="firmware size in kB (1000 bytes)")
    parser.add_argument("--exponent", type=float, default=3.2, help="path loss exponent")
    parser.add_argument("--duty-cycle", type=float, default=1.0,
                        help="gateway duty cycle in percent, for the protocols that have one")
    parser.add_argument("--uplink-interval", type=float, default=3600.0,
                        help="seconds between the periodic uplinks of a LoRaWAN device, which "
                             "pace its setup, of a node of Malumbres and of the pings of an EWS sensor")
    parser.add_argument("--class-b-periodicity", type=int, default=6,
                        help="LoRaWAN Class B ping periodicity; 6 keeps the gateway under 1%%")
    parser.add_argument("--class-b-unicast-slots", type=int, default=1,
                        help="unicast ping slots a LoRaWAN Class B device opens per beacon period "
                             "next to those of the multicast session; 1 is the fewest LoRaWAN allows")
    parser.add_argument("--lorawan-setup-attempts", type=int, default=3,
                        help="how often a LoRaWAN setup command can be tried on a device; every "
                             "attempt adds two uplink intervals to the campaign")
    parser.add_argument("--sequential-max-hours", type=float, default=24.0,
                        help="hours after which the gateway of the sequential SF scheme on "
                             "LoRaWAN gives up; also bounds how long those runs take")
    parser.add_argument("--ews-tx-power", type=int, default=14,
                        help="transmit power in dBm of the EWS sensors, which is 10 in the real "
                             "system; every other device sends at 14")
    parser.add_argument("--ews-updates-per-hour", type=int, default=4,
                        help="sensors the EWS gateway updates per uplink interval; 4 transfers of "
                             "100 kB are what its 100 s per hour on each of 7 channels has room for")
    parser.add_argument("--sensitivity", type=float, default=-105.0,
                        help="receiver sensitivity in dBm at SF7 of every radio, 2.5 dB better "
                             "per spreading factor up")
    parser.add_argument("--shadowing", type=float, default=0.0,
                        help="standard deviation in dB of the shadowing, drawn for every frame")
    parser.add_argument("--loss", type=float, default=0.0,
                        help="share of the frames (0 to 1) every receiver loses, in both directions")
    parser.add_argument("--seeds", nargs="+", default=["1"], metavar="SEED",
                        help="one campaign per seed, which sets the node placement and every "
                             "protocol's own seed: numbers and ranges such as 1-100")
    parser.add_argument("--only", nargs="+", default=None, help="run only these protocol names")
    parser.add_argument("--jobs", type=int, default=os.cpu_count())
    args = parser.parse_args()

    seeds = seed_list(args.seeds)
    name = f"n{args.nodes}_r{args.radius:g}_fw{args.firmware_kb:g}kb"
    if args.exponent != 3.2:
        name += f"_exp{args.exponent:g}"
    if args.shadowing:
        name += f"_shadow{args.shadowing:g}"
    name += f"_sens{args.sensitivity:g}"
    if args.ews_tx_power != 14:
        name += f"_ewstx{args.ews_tx_power}"
    if args.loss:
        name += f"_loss{args.loss:g}"
    # Every other option that changes a result, when it is not at its default: two runs that
    # differ in one of them must not share a directory, or `--only` would mix their results.
    for (option, tag) in [
        ("duty_cycle", "dc"), ("uplink_interval", "ul"), ("class_b_periodicity", "bper"),
        ("class_b_unicast_slots", "bslots"), ("lorawan_setup_attempts", "setup"),
        ("sequential_max_hours", "seqh"), ("ews_updates_per_hour", "ewsper"),
    ]:
        if getattr(args, option) != parser.get_default(option):
            name += f"_{tag}{getattr(args, option):g}"
    scenario = HERE / "data" / name
    order = [variant.name for variant in variants(args, 0, scenario, scenario)]
    names = [name for name in order if not args.only or name in args.only]
    print(f"{len(names)} protocols on {args.nodes} nodes within {args.radius:g} m, "
          f"{args.firmware_kb:g} kB firmware, {len(seeds)} campaign{'s' if len(seeds) > 1 else ''}")

    failed = []
    with ThreadPoolExecutor(max_workers=args.jobs) as pool:
        pending = {}
        for seed in seeds:
            out = scenario / f"seed{seed}"
            out.mkdir(parents=True, exist_ok=True)
            layout = out / "layout.csv"
            write_layout(layout, uniform_disc(args.nodes, args.radius, random.Random(seed)))
            chosen = [v for v in variants(args, seed, layout, out) if v.name in names]
            pending[out] = [pool.submit(run, variant, out) for variant in chosen]
        for (out, runs) in pending.items():
            try:
                nodes = pd.concat([job.result() for job in runs], ignore_index=True)
            except RuntimeError as error:
                # One campaign that fails must not cost the others their results.
                print(f"  {out.name} is left out: {error}", flush=True)
                failed.append(out.name)
                continue
            if args.only and (out / "comparison_nodes.csv").exists():
                # A rerun of some protocols keeps the earlier results of the others.
                earlier = pd.read_csv(out / "comparison_nodes.csv")
                # Results of protocols that are no longer part of the comparison are dropped.
                kept = earlier[earlier["protocol"].isin(order) & ~earlier["protocol"].isin(nodes["protocol"])]
                nodes = pd.concat([kept, nodes], ignore_index=True)
                nodes = nodes.sort_values("protocol", key=lambda names: names.map(order.index), kind="stable")
            nodes.to_csv(out / "comparison_nodes.csv", index=False, float_format="%.6g")
            summarise(nodes).to_csv(out / "comparison_summary.csv", index=False, float_format="%.6g")

    # Every campaign of this scenario that is on disk, those of earlier runs included.
    found = sorted(scenario.glob("seed*/comparison_summary.csv"), key=lambda file: int(file.parent.name[4:]))
    if not found:
        sys.exit("no campaign completed")
    campaigns = pd.concat(
        [pd.read_csv(file).assign(seed=int(file.parent.name[4:])) for file in found], ignore_index=True,
    )
    campaigns = campaigns[campaigns["protocol"].isin(order)]
    campaigns = campaigns.sort_values("protocol", key=lambda names: names.map(order.index), kind="stable")
    campaigns.insert(0, "seed", campaigns.pop("seed"))
    campaigns.to_csv(scenario / "comparison_campaigns.csv", index=False, float_format="%.6g")

    summary = aggregate(campaigns)
    summary.to_csv(scenario / "comparison_summary.csv", index=False, float_format="%.6g")
    shown = summary.drop(columns=["protocol", "energy_min_j"]).rename(columns={"label": "protocol"})
    print(shown.to_string(index=False, float_format=lambda value: f"{value:.3g}"))

    count = len(found)
    subtitle = (
        f"{args.nodes} nodes within {args.radius:g} m, {args.firmware_kb:g} kB image, SF7, "
        f"exponent {args.exponent:g}, {args.shadowing:g} dB shadowing, "
        f"{f'{args.loss:.0%} frame loss' if args.loss else 'no loss'}; "
    ) + (
        "one campaign; dot: mean device, line: best to worst device" if count == 1 else
        f"{count} campaigns\ndot: mean of the campaigns ± 95% confidence interval, "
        f"line: best to worst device, shortest to longest campaign"
    )
    plot(summary, scenario / "comparison.png", subtitle)
    print(f"results in {scenario}")
    if failed:
        sys.exit(f"failed: {', '.join(failed)}")


if __name__ == "__main__":
    main()
