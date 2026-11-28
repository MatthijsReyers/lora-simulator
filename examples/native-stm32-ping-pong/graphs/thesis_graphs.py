#!/usr/bin/env python3
"""
Thesis figures of the STM32 ping pong measurements: two NUCLEO-WL55JC1 boards measured with
Joulescopes next to the same firmware running in the simulator (NucleoWL55PowerProfile, 5 V).

    python papers/stm32-ping-pong/thesis_graphs.py     # writes *.pdf and *.png next to this script

The measurement data and its loaders (plot_results.py, check_run.py) live in
measurements/stm32_ping_pong/, which is not tracked because of the size of the captures.

Colour is the board (board A blue, board B red). Simulated is always a dashed line. In the trace
the raw measurement (joulescope.jls) is drawn per 2 ms as a light area from its minimum to its
maximum with the mean as a solid line, and the simulated power dashed in dark grey. In the sweeps
measured are solid lines with markers and simulated dashed lines in the board's colour.
The simulator only models the radio, so measured power is shown relative to each board's own
idle floor (CPU in Stop 1, radio in standby: the firmware never puts the radio to sleep, it falls
back to standby after every TX and RX). That floor differs ~30 mW between the boards and is not
part of what the simulator predicts. The simulated power is shown relative to the same state,
the radio in standby (SIM_FLOOR), so both start from zero between the messages.
"""
import csv
import functools
import os
import sys

import matplotlib
import numpy as np
matplotlib.use('Agg')
import matplotlib.pyplot as plt
from matplotlib.lines import Line2D

HERE = os.path.dirname(os.path.realpath(__file__))
ROOT = os.path.join(HERE, '..', '..')
DATA_DIR = os.path.join(ROOT, 'measurements', 'stm32_ping_pong')
sys.path.insert(0, DATA_DIR)
sys.path.insert(0, ROOT)
from colors import BLUE, BLUE_DARK, RED, RED_DARK  # noqa: E402
from plot_results import RUNS, SETTLE, load, mean_measured, mean_simulated, first_tx_after  # noqa: E402
from simulator.lora.radio_power_profile import NucleoWL55PowerProfile  # noqa: E402

OUT_DIR = HERE
RAW_BIN = 1e-5  # [s] transmission edges are found in the raw 1 MHz samples averaged over 0.01 ms
TRACE_BIN = 2e-3  # [s] the trace draws the mean and the min-max range of the raw samples per 2 ms
SIM_TRACE = '#3a3a3a'  # simulated power in the trace, the same for both boards
TX_THRESHOLD = 0.05  # [W] above idle: transmitting draws at least ~65 mW more, receiving up to ~37 mW
BOARDS = {  # letter -> (measured colour, simulated colour, marker)
    'A': (BLUE, BLUE_DARK, 'o'),
    'B': (RED, RED_DARK, 's'),
}
# [W] simulated radio power in standby, where it waits between the messages (see the docstring)
SIM_FLOOR = NucleoWL55PowerProfile().standby_power()
HARDWARE, SIMULATOR = BLUE_DARK, RED_DARK  # cycle time has no board identity

plt.rcdefaults()  # undo the quick-look style that importing plot_results.py sets
plt.rcParams.update({
    'font.size': 10, 'axes.titlesize': 11, 'axes.labelsize': 10, 'legend.fontsize': 'small',
    'axes.grid': True, 'grid.color': '#d9d9d9', 'grid.linewidth': 0.6,
    'axes.spines.top': False, 'axes.spines.right': False, 'axes.axisbelow': True,
    'pdf.fonttype': 42,  # embed TrueType so the PDF text stays text
})


def save(fig, name):
    os.makedirs(OUT_DIR, exist_ok=True)
    # The PDF is vector, dpi only matters if a figure has rasterized parts.
    for ext, dpi in (('pdf', 600), ('png', 200)):
        fig.savefig(os.path.join(OUT_DIR, f'{name}.{ext}'), dpi=dpi, bbox_inches='tight')
    plt.close(fig)


def idle_floor(trace):
    """ The board's power with the CPU stopped and the radio in standby: the 10th percentile after start-up. """
    values = sorted(p for t, p in trace if t > SETTLE)
    return values[len(values) // 10]


def board_means(run_data):
    """ Mean power per board above its idle floor, measured and simulated [W]. """
    _, measured, simulated, _ = run_data
    return {letter: (mean_measured(measured[letter]) - idle_floor(measured[letter]), mean_simulated(simulated[letter]) - SIM_FLOOR)
            for letter in BOARDS if letter in measured and letter in simulated}


def raw_power(run, params, letter, start, duration, bin_s=RAW_BIN, spread=False):
    """
    A board's power from the raw 1 MHz Joulescope capture (joulescope.jls), averaged over bins of
    bin_s seconds. start is in seconds since boot, like the times of load(). Returns (times of
    the bin starts, watts) as numpy arrays, with spread=True (times, mean, min, max).
    """
    boot = params['host_time_boards_reset'] - params['host_time_capture_start']
    reader = jls_reader(run)
    source = next(s.source_id for s in reader.sources.values()
                  if s.name.endswith(params['boards'][letter]['joulescope']))
    signals = {s.name: s for s in reader.signals.values() if s.source_id == source}
    fs = signals['current'].sample_rate
    per_bin = round(bin_s * fs)
    first, count = round((start + boot) * fs), round(duration * fs) // per_bin * per_bin
    i = reader.fsr(signals['current'].signal_id, first, count)
    v = reader.fsr(signals['voltage'].signal_id, first, count)
    samples = (i * v).reshape(-1, per_bin)
    watts = samples.mean(axis=1)
    times = start + np.arange(len(watts)) * per_bin / fs
    if spread:
        return times, watts, samples.min(axis=1), samples.max(axis=1)
    return times, watts


@functools.cache
def jls_reader(run):
    import pyjls  # only the trace needs the raw capture
    return pyjls.Reader(os.path.join(DATA_DIR, run, 'joulescope.jls'))


def tx_ends(measured, letter, after=SETTLE):
    """
    Ends of the transmissions of a board, from the 10 ms averages: the time of the first window
    back below the TX threshold. Those times are window ends, so a transmission ends in the
    20 ms before (the window before can be partly transmitting and still below the threshold).
    """
    floor = idle_floor(measured[letter])
    trace = [(t, p - floor) for t, p in measured[letter] if t > after]
    return [t for (_, before), (t, p) in zip(trace, trace[1:]) if before > TX_THRESHOLD >= p]


def transmissions(t, above_idle, shortest=1e-3):
    """
    (start, end) of every transmission in a raw trace: a stretch above TX_THRESHOLD of at least
    `shortest` seconds. That leaves out the short spikes (tens of microseconds, over 100 mW) when
    the radio starts its TCXO, about 10 ms before every transmission and reception.
    """
    above = np.flatnonzero(above_idle > TX_THRESHOLD)
    if len(above) == 0:
        return []
    dt = t[1] - t[0]
    stretches = np.split(above, np.flatnonzero(np.diff(above) > 1) + 1)
    return [(t[s[0]], t[s[-1]] + dt) for s in stretches if len(s) * dt >= shortest]


@functools.cache
def scope_offset(run):
    """
    How far the Joulescope of board B runs ahead of the one of board A, as (offset at t = 0 [s],
    drift [s/s]): an event at time t on board A shows up at t + offset + drift * t on board B.
    The two Joulescopes share no clock, so this comes from the radios. When one board's
    transmission ends the other board's receiver finishes (RX power drops to standby) a fixed
    latency later, the same in both directions. Over a cycle A -> B gives latency + offset and
    B -> A latency - offset, a line through all cycles gives the offset and the drift.
    """
    params, measured, _, _ = load(run)
    floor = {letter: idle_floor(measured[letter]) for letter in ('A', 'B')}

    def tx_end_to_rx_end(tx, rx, coarse):
        """ (end of the transmission, latency to the end of reception) or None if not received. """
        t, p = raw_power(run, params, tx, coarse - 0.03, 0.04, bin_s=1e-5)
        sending = transmissions(t, p - floor[tx])
        if not sending:
            return None
        tx_end = sending[-1][1]
        # The receiver finishes up to a symbol after the transmitter (~30 ms at SF12).
        t, p = raw_power(run, params, rx, tx_end - 0.01, 0.1, bin_s=1e-5)
        p = p - floor[rx]
        half_rx = np.median(p[t < tx_end - 0.002]) / 2
        done = np.flatnonzero((t > tx_end - 0.005) & (p < half_rx))
        if half_rx < 0.005 or len(done) == 0:  # the other board was not receiving
            return None
        return tx_end, t[done[0]] - tx_end

    def latencies(tx, rx):
        return [x for x in (tx_end_to_rx_end(tx, rx, t) for t in tx_ends(measured, tx)) if x is not None]

    a_to_b, b_to_a = latencies('A', 'B'), latencies('B', 'A')
    points = []
    for t, there in a_to_b:  # pair with the reply in the same cycle
        back = [d for u, d in b_to_a if 0 < u - t < 10]
        if back:
            points.append((t, (there - back[0]) / 2))
    t, x = np.array(points).T
    drift, offset = np.polyfit(t, x, 1)
    keep = abs(x - (offset + drift * t)) < 50e-6  # leave out cycles that went wrong
    drift, offset = np.polyfit(t[keep], x[keep], 1)
    return offset, drift


def draw_trace(axes, data, run='baseline-1', span=2.3, lead=0.1):
    """
    One ping pong cycle of both boards on two axes: the raw measurement above idle against the
    simulated radio. Both are aligned on the start of a transmission of board A, placed at `lead`
    seconds. Later events drift apart by the firmware's CPU time, which the simulator does not
    model. Board B's Joulescope has its own clock, its trace is moved onto board A's with
    scope_offset(). Returns the alignment: (t_hw, t_sim, {letter: skew}), where x = 0 is t_hw on
    board A's Joulescope, t_hw + skew on the board's own and t_sim in the simulation.
    """
    params, measured, simulated, _ = data[run]
    # Find a transmission of board A in the 10 ms averages, then its exact start in the raw data.
    ta, pa = zip(*measured['A'])
    floor_a = idle_floor(measured['A'])
    coarse = first_tx_after(ta, pa, 20.0, floor_a + TX_THRESHOLD)
    t, p = raw_power(run, params, 'A', coarse - 0.05, 0.1)
    t_hw = transmissions(t, p - floor_a)[0][0] - lead
    sa = simulated['A']
    t_sim = first_tx_after([s[0] for s in sa], [s[1] for s in sa], 20.0, TX_THRESHOLD) - lead

    skews = {}
    for ax, letter in zip(axes, ('A', 'B')):
        light, dark, _ = BOARDS[letter]
        floor = idle_floor(measured[letter])
        skew = 0.0
        if letter == 'B':
            offset, drift = scope_offset(run)
            skew = offset + drift * t_hw
            print(f'{run}: board B Joulescope {1e3 * offset:+.3f} ms {1e6 * drift:+.2f} ppm, '
                  f'{1e3 * skew:+.3f} ms in the trace')
        skews[letter] = skew
        t, p = raw_power(run, params, letter, t_hw + skew, span)
        t = t - skew
        sim = [(t - t_sim, 1e3 * (p - SIM_FLOOR)) for t, p, _ in simulated[letter] if t_sim - 3 <= t <= t_sim + span]
        # Drawn per TRACE_BIN: the range of the raw samples as an area, their mean as a line.
        tb, mean, low, high = raw_power(run, params, letter, t_hw + skew, span, bin_s=TRACE_BIN, spread=True)
        tb = tb - skew - t_hw
        ax.fill_between(tb, 1e3 * (low - floor), 1e3 * (high - floor), color=light, alpha=0.6, linewidth=0,
                        step='post', label='Measured min–max')
        ax.step(tb, 1e3 * (mean - floor), where='post', color=dark, linewidth=0.9,
                label='Measured mean')
        ax.step(*zip(*sim), where='post', color=SIM_TRACE, linewidth=1.1, linestyle='--', label='Simulated')
        # Label every transmission with how much later it starts on the hardware.
        hw_tx = [start - t_hw for start, _ in transmissions(t, p - floor)]
        sim_tx = [t1 - t_sim for (t1, p1, _), (_, p0, _) in zip(simulated[letter][1:], simulated[letter])
                  if p1 > TX_THRESHOLD >= p0 and 0 <= t1 - t_sim <= span]
        for start in sim_tx:
            nearest = min(hw_tx, key=lambda h: abs(h - start), default=None)
            if nearest is not None and abs(nearest - start) < 0.1:
                late = 1e3 * (nearest - start)
                right = start > span / 2  # keep the label inside the axes
                ax.annotate(f'{late:+.1f} ms' if abs(late) >= 0.05 else 'aligned', (start, 185),
                            xytext=(-4 if right else 14, 0), textcoords='offset points', fontsize=8,
                            color=SIM_TRACE, va='center', ha='right' if right else 'left')
        ax.set_title(f"Board {letter} ({params['boards'][letter]['firmware_id']})", loc='left')
        ax.set_ylabel('Power above idle (mW)')
        ax.set_ylim(0, 200)
        ax.legend(loc='lower right', bbox_to_anchor=(1.0, 1.0), ncols=3, frameon=False)
    return t_hw, t_sim, skews


def figure_trace(data, run='baseline-1', span=2.3, lead=0.1):
    """ The power trace of draw_trace() on its own. """
    fig, axes = plt.subplots(2, 1, figsize=(7, 4.6), sharex=True, sharey=True)
    draw_trace(axes, data, run, span, lead)
    axes[-1].set_xlim(0, span)
    axes[-1].set_xlabel('Time (s)')
    fig.tight_layout()
    save(fig, f'ping_pong_trace_{run}')


def trace_cycle_times():
    """
    {run: (measured, simulated)} cycle time [ms] from the power traces: the mean steady-state
    cycle (TX start to TX start) that energy_analysis.py writes to energy_per_cycle.csv. Board A
    for the paired runs, like cycle_time_analysis.py, and the transmitting board for a lone node.
    """
    cycles = {}
    with open(os.path.join(HERE, 'energy_per_cycle.csv')) as f:
        for row in csv.DictReader(f):
            if row['board'] == 'A' or row['scenario'] != 'paired':
                cycles.setdefault(row['run'], {})[row['source']] = float(row['T_ms'])
    return {run: (c['measured'], c['simulated']) for run, c in cycles.items()}


def figure_cycle_time(data):
    """
    Measured and simulated cycle time per run, labelled with measured - simulated in ms. Both
    come from the power traces (trace_cycle_times), not from the host timestamps of the UART logs.
    """
    cycles = trace_cycle_times()
    names = [n for n in ('baseline-1', 'lone-A', 'lone-B', 'sf8', 'sf9', 'sf10', 'sf11', 'sf12',
                         'payload64', 'payload200', 'txpower0', 'txpower7') if n in data]
    labels = {'baseline-1': 'Baseline', 'lone-A': 'Lone A', 'lone-B': 'Lone B', 'sf8': 'SF8', 'sf9': 'SF9',
              'sf10': 'SF10', 'sf11': 'SF11', 'sf12': 'SF12', 'payload64': '64 B', 'payload200': '200 B',
              'txpower0': '0 dBm', 'txpower7': '7 dBm'}
    fig, ax = plt.subplots(figsize=(7, 3.4))
    for i, run in enumerate(names):
        hw, sim = cycles[run]
        ax.bar(i - 0.2, hw, 0.38, color=HARDWARE, label='Measured' if i == 0 else None)
        ax.bar(i + 0.2, sim, 0.38, color=SIMULATOR, label='Simulated' if i == 0 else None)
        ax.text(i, max(hw, sim) + 60, f'{hw - sim:+.1f} ms', ha='center', fontsize=6.8)
    ax.set_xticks(range(len(names)), [labels[n] for n in names], rotation=45, ha='right')
    ax.set_ylabel('Cycle time (ms)')
    ax.set_ylim(0, 4600)
    ax.grid(axis='x', visible=False)
    ax.legend(loc='lower left', bbox_to_anchor=(0, 1.0), ncols=2, frameon=False)
    fig.tight_layout()
    save(fig, 'ping_pong_cycle_time')


def figure_sweeps(data):
    """ Change in mean power against the baseline for the SF, payload and TX power sweeps. """
    baselines = [board_means(data[r]) for r in ('baseline-1', 'baseline-2', 'baseline-3') if r in data]
    base = {letter: tuple(sum(b[letter][k] for b in baselines) / len(baselines) for k in (0, 1)) for letter in BOARDS}
    sweeps = [
        ('Spreading factor', [('7', None), ('8', 'sf8'), ('9', 'sf9'), ('10', 'sf10'), ('11', 'sf11'), ('12', 'sf12')]),
        ('Payload (bytes)', [('4', None), ('64', 'payload64'), ('200', 'payload200')]),
        ('TX power (dBm)', [('0', 'txpower0'), ('7', 'txpower7'), ('14', None)]),
    ]
    fig, axes = plt.subplots(1, 3, figsize=(7, 2.9), gridspec_kw={'width_ratios': [2, 1.2, 1.2]})
    for ax, (title, points) in zip(axes, sweeps):
        points = [p for p in points if p[1] is None or p[1] in data]
        xs = range(len(points))
        for letter, (light, dark, marker) in BOARDS.items():
            means = [board_means(data[run])[letter] if run else base[letter] for _, run in points]
            sim = [1e3 * (m[1] - base[letter][1]) for m in means]
            hw = [1e3 * (m[0] - base[letter][0]) for m in means]
            ax.plot(xs, sim, color=dark, linewidth=1.5, linestyle='--', zorder=2)
            ax.plot(xs, hw, linestyle='-', linewidth=1.5, marker=marker, markersize=6, color=dark,
                    markeredgecolor='white', markeredgewidth=0.8, zorder=3)
        ax.set_xticks(xs, [p[0] for p in points])
        ax.set_xlabel(title)
        ax.axhline(0, color='#8c8c8c', linewidth=0.8, zorder=1)
    axes[0].set_ylabel('Change in mean power (mW)')
    handles = [Line2D([], [], color=BOARDS[l][1], marker=BOARDS[l][2], linestyle='-', linewidth=1.5, markeredgecolor='white',
                      label=f'Board {l} (measured)') for l in BOARDS]
    handles += [Line2D([], [], color=BOARDS[l][1], linewidth=1.5, linestyle='--', label=f'Board {l} (simulated)')
                for l in BOARDS]
    fig.legend(handles=handles, loc='lower center', ncols=4, bbox_to_anchor=(0.5, -0.02), frameon=False)
    fig.tight_layout(rect=(0, 0.08, 1, 1))
    save(fig, 'ping_pong_sweeps')

    print('mean power above idle (mW), measured / simulated:')
    for run in [r for r in RUNS if r in data and not r.startswith('lone')]:
        m = board_means(data[run])
        print(f"  {run:11s} " + '  '.join(f"{l} {1e3 * hw:6.2f} / {1e3 * sim:6.2f}" for l, (hw, sim) in m.items()))


if __name__ == '__main__':
    data = {run: load(run) for run in RUNS if os.path.exists(os.path.join(DATA_DIR, run, 'sim_params.json'))}
    figure_trace(data)
    figure_cycle_time(data)
    figure_sweeps(data)
    print('written to', OUT_DIR)
