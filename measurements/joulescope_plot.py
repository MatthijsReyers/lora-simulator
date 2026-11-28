"""
Plot a CSV written by joulescope_dump.py: power over time, one panel per Joulescope.

Usage:
    python measurements/joulescope_plot.py capture.csv [-o capture.png] [--start S] [--end S]
"""
import argparse
import csv
from pathlib import Path

import matplotlib
matplotlib.use('Agg')
import matplotlib.pyplot as plt


def main():
    parser = argparse.ArgumentParser(description='Plot a CSV written by joulescope_dump.py.')
    parser.add_argument('csv_file')
    parser.add_argument('-o', '--output', help='image to write (default: next to the CSV)')
    parser.add_argument('--start', type=float, default=0.0, help='first second to plot')
    parser.add_argument('--end', type=float, help='last second to plot')
    args = parser.parse_args()

    data = {}  # device -> (times, power in mW, energy in J)
    with open(args.csv_file) as f:
        for row in csv.DictReader(f):
            t = float(row['time_s'])
            if t < args.start or (args.end is not None and t > args.end):
                continue
            times, power, energy = data.setdefault(row['device'], ([], [], []))
            times.append(t)
            power.append(float(row['power_W']) * 1e3)
            energy.append(float(row['energy_J']))

    fig, axes = plt.subplots(len(data), 1, figsize=(12, 3.2 * len(data)), sharex=True, squeeze=False)
    for ax, (device, (times, power, energy)) in zip(axes[:, 0], sorted(data.items())):
        used = energy[-1] - energy[0]
        mean = used / (times[-1] - times[0]) * 1e3
        ax.plot(times, power, linewidth=0.8)
        ax.set_title(f'Joulescope {device}: mean {mean:.4g} mW, {used:.4g} J', loc='left', fontsize=10)
        ax.set_ylabel('Power (mW)')
        ax.grid(alpha=0.3)
    axes[-1, 0].set_xlabel('Time (s)')
    fig.tight_layout()

    output = args.output or str(Path(args.csv_file).with_suffix('.png'))
    fig.savefig(output, dpi=130)
    print(f'Wrote {output}')


if __name__ == '__main__':
    main()
