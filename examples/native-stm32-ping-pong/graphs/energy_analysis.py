#!/usr/bin/env python3
"""
Energy per ping pong cycle of the STM32 ping pong runs, measured (Joulescope, whole board at 5 V)
against simulated (NucleoWL55PowerProfile, radio only), split into TX, RX and the rest.

    python papers/stm32-ping-pong/energy_analysis.py   # writes energy_per_cycle.csv and the figures

Method
------
Measured: the raw 1 MHz capture (joulescope.jls) of each board is averaged into 10 us bins (cached
in measurements/stm32_ping_pong/cache/). Every bin is put in a state by its power above the
board's idle floor (CPU in Stop 1, radio in standby, see thesis_graphs.idle_floor):

    TX     above the midpoint between the board's RX and TX levels, in stretches of >= 1 ms
    RX     above the midpoint between the board's TCXO start-up and RX levels, >= 1 ms
    other  everything else: standby with the CPU stopped, TCXO start-up, CPU running, edges

The RX, TCXO and TX levels are the modes of the histogram of that board in that run, so the
thresholds follow the board (board B draws ~10 mW more than board A in every awake radio state).
Simulated: the power steps of the simulator are put in a state by their value: TX above 50 mW,
the profile's RX power, the rest (standby, TCXO start-up).

A cycle is the time from the start of one transmission of a board to the start of its next one.
Only steady-state cycles count: after SETTLE seconds and within 20 ms of the median cycle, the
same rule as the cycle time analysis. Energy per cycle and per state is integrated over each
cycle and averaged over the cycles of the run.

Two boundaries are reported:
    whole board   measured as is; simulated radio power + BOARD_SLEEP_POWER of the profile
                  (the simulator has no CPU model, so CPU running time is not in it)
    above idle    measured minus the board's idle floor; simulated minus radio standby power

Energy error (figure_sweep_error, energy_error.csv), per board, run and boundary:

    error = 100 * (E_sim - E_meas) / E_meas

E_meas and E_sim are the mean energy per steady-state cycle of that run, measured and simulated,
in the same boundary. Positive: the simulator overestimates. The share of a state is
100 * (E_sim,state - E_meas,state) / E_meas, with the same denominator (the measured total, not
the measured energy of that state), so the three shares add up to the error.
Spread: the simulation is deterministic, so the only spread is in the measurement.
    between cycles  SD of the measured energy of the cycles within one run, as % of E_meas.
                    Cycles of one run are not independent repetitions (same boards, same
                    session, back to back), so this is a spread, not a confidence interval.
    between runs    only the baseline has repeats (3 runs); they are drawn as 3 markers. Every
                    other sweep point is a single run and has no run-to-run spread.
"""
import csv
import os
import sys

import numpy as np

HERE = os.path.dirname(os.path.realpath(__file__))
sys.path.insert(0, HERE)
from thesis_graphs import (BOARDS, DATA_DIR, SETTLE, SIM_TRACE, draw_trace, idle_floor, jls_reader, load,  # noqa: E402
                           raw_power, save, transmissions)
from simulator.lora.radio_power_profile import NucleoWL55PowerProfile  # noqa: E402
from colors import MAGENTA_DARK, ORANGE_DARK, YELLOW_LIGHT  # noqa: E402

import matplotlib.pyplot as plt  # noqa: E402  (thesis_graphs sets the backend and the style)
from matplotlib.patches import Patch  # noqa: E402

BIN = 1e-5  # [s]
MIN_STATE = 1e-3  # [s] shortest TX or RX stretch, drops the TCXO start-up spikes
CACHE = os.path.join(DATA_DIR, 'cache')
PROFILE = NucleoWL55PowerProfile(tx_setup='lp_14dbm')
SIM_BOARD = NucleoWL55PowerProfile.BOARD_SLEEP_POWER  # [W] board floor added to the simulated radio
SIM_STANDBY = PROFILE.standby_power()
SIM_TX_THRESHOLD = 0.05  # [W] absolute simulated radio power
STATES = ('TX', 'RX', 'other')
RUNS = ['baseline-1', 'baseline-2', 'baseline-3', 'lone-A', 'lone-B', 'sf8', 'sf9', 'sf10', 'sf11', 'sf12',
        'payload64', 'payload200', 'txpower0', 'txpower7']


def binned_power(run, params, letter):
    """ Power of a board in BIN-second bins from its boot to the end of the capture: (t0, watts). """
    path = os.path.join(CACHE, f'{run}_{letter}.npy')
    boot = params['host_time_boards_reset'] - params['host_time_capture_start']
    if os.path.exists(path):
        return -boot, np.load(path)
    reader = jls_reader(run)
    source = next(s.source_id for s in reader.sources.values()
                  if s.name.endswith(params['boards'][letter]['joulescope']))
    signals = {s.name: s for s in reader.signals.values() if s.source_id == source}
    fs = signals['current'].sample_rate
    per_bin = round(BIN * fs)
    total = min(signals['current'].length, signals['voltage'].length) // per_bin * per_bin
    chunk = per_bin * 1_000_000  # 10 s
    out = []
    for first in range(0, total, chunk):
        n = min(chunk, total - first)
        i = reader.fsr(signals['current'].signal_id, first, n)
        v = reader.fsr(signals['voltage'].signal_id, first, n)
        out.append((i.astype(np.float64) * v).reshape(-1, per_bin).mean(axis=1).astype(np.float32))
    watts = np.concatenate(out)
    os.makedirs(CACHE, exist_ok=True)
    np.save(path, watts)
    return -boot, watts  # time of the first bin, in seconds since boot


def stretches(mask):
    """ (first, last + 1) index of every run of True in mask. """
    edges = np.diff(np.concatenate(([0], mask.view(np.int8), [0])))
    return np.flatnonzero(edges == 1), np.flatnonzero(edges == -1)


def levels(above):
    """ Modes of the RX, TCXO and TX levels above idle [W] in a board's trace. """
    h, e = np.histogram(above, bins=np.arange(0.005, 0.250, 0.001))
    centre = (e[:-1] + e[1:]) / 2
    rx_range = (centre > 0.015) & (centre < 0.060)
    rx = centre[rx_range][np.argmax(h[rx_range])]
    tcxo_range = (centre > 0.004) & (centre < rx - 0.008)
    tcxo = centre[tcxo_range][np.argmax(h[tcxo_range])]
    tx_range = centre > rx + 0.015
    tx = centre[tx_range][np.argmax(h[tx_range])]
    return rx, tcxo, tx


def classify(above):
    """ State per bin: 0 other, 1 RX, 2 TX. Also returns the levels used. """
    rx, tcxo, tx = levels(above)
    state = np.zeros(len(above), np.int8)
    shortest = round(MIN_STATE / BIN)
    for code, mask in ((1, above > (tcxo + rx) / 2), (2, above > (rx + tx) / 2)):
        starts, ends = stretches(mask)
        for s, e in zip(starts, ends):
            if e - s >= shortest:
                state[s:e] = code
    return state, (rx, tcxo, tx)


def steady_cycles(starts):
    """ Pairs of consecutive TX starts [s] after SETTLE within 20 ms of the median cycle. """
    starts = np.asarray([s for s in starts if s > SETTLE])
    periods = np.diff(starts)
    keep = abs(periods - np.median(periods)) < 0.020
    return [(a, b) for a, b, k in zip(starts[:-1], starts[1:], keep) if k]


def measured_cycles(run, params, measured, letter, floor=None):
    t0, watts = binned_power(run, params, letter)
    if floor is None:
        floor = idle_floor(measured[letter])
    above = np.nan_to_num(watts.astype(np.float64) - floor)  # gaps in the capture: see below
    after = int((SETTLE - t0) / BIN)
    state, lv = classify(above[after:])
    state = np.concatenate((np.zeros(after, np.int8), state))
    tx_starts, _ = stretches(state == 2)
    cycles, gaps = [], 0
    for a, b in steady_cycles(t0 + tx_starts * BIN):
        i, j = round((a - t0) / BIN), round((b - t0) / BIN)
        w, s = watts[i:j].astype(np.float64), state[i:j]
        if np.isnan(w).any():  # samples missing from the capture (USB dropout): leave the cycle out
            gaps += 1
            continue
        row = {'T': (j - i) * BIN}
        for code, name in ((2, 'TX'), (1, 'RX'), (0, 'other')):
            sel = s == code
            row[f't_{name}'] = sel.sum() * BIN
            row[f'E_{name}'] = w[sel].sum() * BIN  # whole board
            row[f'A_{name}'] = (w[sel] - floor).sum() * BIN  # above idle
        cycles.append(row)
    return cycles, floor, lv, (t0, watts), gaps


def cycle_totals(cycles, prefix):
    """ Energy [J] of every cycle in a boundary: 'E' whole board, 'A' above idle. """
    return [sum(c[f'{prefix}_{s}'] for s in STATES) for c in cycles]


def simulated_cycles(steps):
    """ The same per cycle from the simulated power steps (time, radio watts, cumulative joules). """
    t = np.array([s[0] for s in steps])
    p = np.array([s[1] for s in steps])
    starts = t[1:][(p[1:] > SIM_TX_THRESHOLD) & (p[:-1] <= SIM_TX_THRESHOLD)]
    rx_level = np.median(p[(p > 0.020) & (p < SIM_TX_THRESHOLD)])
    cycles = []
    for a, b in steady_cycles(starts):
        # Integrate the step function over [a, b).
        idx = np.flatnonzero((t >= a) & (t < b))
        seg_t = np.append(t[idx], b)
        seg_p = p[idx]
        dt = np.diff(seg_t)
        code = np.where(seg_p > SIM_TX_THRESHOLD, 2, np.where(np.isclose(seg_p, rx_level), 1, 0))
        row = {'T': b - a}
        for c, name in ((2, 'TX'), (1, 'RX'), (0, 'other')):
            sel = code == c
            row[f't_{name}'] = dt[sel].sum()
            row[f'E_{name}'] = ((seg_p[sel] + SIM_BOARD) * dt[sel]).sum()
            row[f'A_{name}'] = ((seg_p[sel] - SIM_STANDBY) * dt[sel]).sum()
        cycles.append(row)
    return cycles


def summarise(cycles):
    keys = cycles[0].keys()
    mean = {k: float(np.mean([c[k] for c in cycles])) for k in keys}
    std = {k: float(np.std([c[k] for c in cycles], ddof=1)) for k in keys}
    mean['E'] = sum(mean[f'E_{s}'] for s in STATES)
    mean['A'] = sum(mean[f'A_{s}'] for s in STATES)
    std['E'] = float(np.std([sum(c[f'E_{s}'] for s in STATES) for c in cycles], ddof=1))
    std['A'] = float(np.std([sum(c[f'A_{s}'] for s in STATES) for c in cycles], ddof=1))
    return mean, std, len(cycles)


def stats_csv_energy(run, params, letter, a, b):
    """ Whole-board energy between a and b [s since boot] from the Joulescope's own accumulator. """
    boot = params['host_time_boards_reset'] - params['host_time_capture_start']
    scope = params['boards'][letter]['joulescope']
    rows = [(float(r['time_s']) - boot, float(r['energy_J'])) for r in
            csv.DictReader(open(os.path.join(DATA_DIR, run, 'joulescope_stats.csv'))) if r['device'] == scope]
    t, e = np.array(rows).T
    return np.interp(b, t, e) - np.interp(a, t, e)


def analyse():
    results = []
    # In a lone node run the board is almost never idle (it receives until its timeout and goes
    # straight back to receiving after the PING), so its idle floor is taken from the same board
    # in the baseline runs of the same session (they agree within 0.01 mW).
    baseline_floor = {}
    for run in BASELINES:
        _, measured, _, _ = load(run)
        for letter in BOARDS:
            baseline_floor.setdefault(letter, []).append(idle_floor(measured[letter]))
    baseline_floor = {k: float(np.mean(v)) for k, v in baseline_floor.items()}
    for run in RUNS:
        if not os.path.exists(os.path.join(DATA_DIR, run, 'sim_params.json')):
            continue
        params, measured, simulated, _ = load(run)
        for letter in BOARDS:
            if letter not in simulated:
                continue  # the erased board of a lone node run
            lone = params['scenario'] == 'lone node'
            hw_cycles, floor, lv, (t0, watts), gaps = measured_cycles(
                run, params, measured, letter, baseline_floor[letter] if lone else None)
            hw, hw_std, n_hw = summarise(hw_cycles)
            sim, sim_std, n_sim = summarise(simulated_cycles(simulated[letter]))
            # Cross-check the 10 us integration against the Joulescope's accumulator over the
            # same span of whole cycles.
            span = (SETTLE + 1.0, t0 + len(watts) * BIN - 1.0)
            i, j = round((span[0] - t0) / BIN), round((span[1] - t0) / BIN)
            ours = np.nansum(watts[i:j].astype(np.float64)) * BIN + np.isnan(watts[i:j]).sum() * BIN * floor
            theirs = stats_csv_energy(run, params, letter, *span)
            results.append({'run': run, 'board': letter, 'scenario': params['scenario'], 'floor': floor,
                            'levels': lv, 'hw': hw, 'hw_std': hw_std, 'n_hw': n_hw,
                            'sim': sim, 'sim_std': sim_std, 'n_sim': n_sim, 'gap_cycles': gaps,
                            'hw_cycles': {k: cycle_totals(hw_cycles, k) for k in ('E', 'A')},
                            'missing_s': float(np.isnan(watts).sum() * BIN),
                            'integration_check': (ours - theirs) / theirs})
            print(f"{run:11s} {letter}  n={n_hw:2d}/{n_sim:2d}  floor {1e3 * floor:6.2f} mW  "
                  f"levels rx/tcxo/tx {', '.join(f'{1e3 * x:.1f}' for x in lv)} mW  "
                  f"whole {1e3 * hw['E']:7.2f}/{1e3 * sim['E']:7.2f} mJ  above {1e3 * hw['A']:6.2f}/{1e3 * sim['A']:6.2f} mJ  "
                  f"acc check {100 * results[-1]['integration_check']:+.3f}%  gap cycles {gaps}", flush=True)
    return results


def write_csv(results):
    path = os.path.join(HERE, 'energy_per_cycle.csv')
    fields = ['run', 'board', 'scenario', 'source', 'cycles', 'floor_mW', 'T_ms', 'T_std_ms']
    for s in STATES:
        fields += [f't_{s}_ms', f'E_{s}_mJ', f'A_{s}_mJ']
    fields += ['E_mJ', 'E_std_mJ', 'A_mJ', 'A_std_mJ']
    with open(path, 'w', newline='') as f:
        w = csv.DictWriter(f, fields)
        w.writeheader()
        for r in results:
            for source, n in (('measured', r['n_hw']), ('simulated', r['n_sim'])):
                m, sd = (r['hw'], r['hw_std']) if source == 'measured' else (r['sim'], r['sim_std'])
                row = {'run': r['run'], 'board': r['board'], 'scenario': r['scenario'], 'source': source,
                       'cycles': n, 'floor_mW': f"{1e3 * (r['floor'] if source == 'measured' else SIM_BOARD + SIM_STANDBY):.3f}",
                       'T_ms': f"{1e3 * m['T']:.3f}", 'T_std_ms': f"{1e3 * sd['T']:.3f}",
                       'E_mJ': f"{1e3 * m['E']:.4f}", 'E_std_mJ': f"{1e3 * sd['E']:.4f}",
                       'A_mJ': f"{1e3 * m['A']:.4f}", 'A_std_mJ': f"{1e3 * sd['A']:.4f}"}
                for s in STATES:
                    row[f't_{s}_ms'] = f"{1e3 * m[f't_{s}']:.3f}"
                    row[f'E_{s}_mJ'] = f"{1e3 * m[f'E_{s}']:.4f}"
                    row[f'A_{s}_mJ'] = f"{1e3 * m[f'A_{s}']:.4f}"
                w.writerow(row)
    print('wrote', path)


# The thesis colours (colors.py), not blue or red: those are the boards in the other figures.
STATE_COLORS = {'TX': ORANGE_DARK, 'RX': MAGENTA_DARK, 'other': YELLOW_LIGHT}
STATE_LABELS = {'TX': 'TX', 'RX': 'RX', 'other': 'Idle and other'}
BASELINES = ('baseline-1', 'baseline-2', 'baseline-3')


def group(results, runs, board):
    """ Mean over runs of the measured and simulated per-cycle values, plus the run-to-run range. """
    rows = [r for r in results if r['run'] in runs and r['board'] == board]
    out = {}
    for source in ('hw', 'sim'):
        keys = rows[0][source].keys()
        out[source] = {k: float(np.mean([r[source][k] for r in rows])) for k in keys}
        out[source + '_range'] = {k: (min(r[source][k] for r in rows), max(r[source][k] for r in rows)) for k in keys}
    out['n_runs'] = len(rows)
    out['n_cycles'] = sum(r['n_hw'] for r in rows)
    return out


def figure_stacked(results):
    groups = [('Paired\nboard A', BASELINES, 'A'), ('Paired\nboard B', BASELINES, 'B'),
              ('Lone node\nboard A', ('lone-A',), 'A'), ('Lone node\nboard B', ('lone-B',), 'B')]
    data = [(label, group(results, runs, board)) for label, runs, board in groups]
    fig, axes = plt.subplots(1, 2, figsize=(7, 3.3))
    width = 0.36
    for ax, prefix, title in ((axes[0], 'E', 'Whole board'), (axes[1], 'A', 'Above idle floor')):
        top = 0
        for i, (label, g) in enumerate(data):
            for dx, source in ((-width / 2 - 0.01, 'hw'), (width / 2 + 0.01, 'sim')):
                bottom = 0.0
                for s in ('other', 'RX', 'TX'):
                    value = 1e3 * g[source][f'{prefix}_{s}']
                    ax.bar(i + dx, value, width, bottom=bottom, color=STATE_COLORS[s], edgecolor='white',
                           linewidth=1.0, hatch='////' if source == 'sim' else None)
                    bottom += value
                top = max(top, bottom)
            hw = sum(g['hw'][f'{prefix}_{s}'] for s in STATES)
            sim = sum(g['sim'][f'{prefix}_{s}'] for s in STATES)
            ax.text(i, 1e3 * max(hw, sim) * 1.02, f'{100 * (sim - hw) / hw:+.1f}%', ha='center', va='bottom', fontsize=7.5)
        ax.set_xticks(range(len(data)), [label for label, _ in data], fontsize=8)
        ax.set_title(title, loc='left')
        ax.set_ylim(0, top * 1.12)
        ax.grid(axis='x', visible=False)
    axes[0].set_ylabel('Energy per cycle (mJ)')
    handles = [Patch(facecolor=STATE_COLORS[s], label=STATE_LABELS[s]) for s in ('TX', 'RX', 'other')]
    handles += [Patch(facecolor='white', edgecolor='#555555', label='Measured (left bar)'),
                Patch(facecolor='white', edgecolor='#555555', hatch='////', label='Simulated (right bar)')]
    fig.legend(handles=handles, loc='lower center', ncols=5, bbox_to_anchor=(0.5, -0.03), frameon=False, fontsize=7.5)
    fig.tight_layout(rect=(0, 0.07, 1, 1))
    save(fig, 'ping_pong_energy_per_cycle')
    return data


SWEEPS = [
    ('Spreading factor', [('7', BASELINES), ('8', ('sf8',)), ('9', ('sf9',)), ('10', ('sf10',)),
                          ('11', ('sf11',)), ('12', ('sf12',))]),
    ('Payload (bytes)', [('4', BASELINES), ('64', ('payload64',)), ('200', ('payload200',))]),
    ('TX power (dBm)', [('0', ('txpower0',)), ('7', ('txpower7',)), ('14', BASELINES)]),
]
BOUNDARIES = {'A': ('above idle', ''), 'E': ('whole board', '_whole_board')}  # prefix -> (name, file suffix)


def run_error(r, prefix):
    """ Error of one run and board, see the docstring: (net %, {state: share %}, cycle SD %). """
    measured = r['hw'][prefix]
    shares = {s: 100 * (r['sim'][f'{prefix}_{s}'] - r['hw'][f'{prefix}_{s}']) / measured for s in STATES}
    return 100 * (r['sim'][prefix] - measured) / measured, shares, 100 * r['hw_std'][prefix] / measured


def write_error_csv(results):
    """ Every number of the sweep figures, one row per run, board and boundary. """
    path = os.path.join(HERE, 'energy_error.csv')
    fields = ['run', 'board', 'scenario', 'boundary', 'cycles_measured', 'cycles_simulated', 'E_meas_mJ', 'E_sim_mJ',
              'error_pct', 'share_TX_pct', 'share_RX_pct', 'share_other_pct', 'cycle_sd_mJ', 'cycle_sd_pct',
              'cycle_min_pct', 'cycle_max_pct']
    with open(path, 'w', newline='') as f:
        w = csv.DictWriter(f, fields)
        w.writeheader()
        for r in results:
            for prefix, (boundary, _) in BOUNDARIES.items():
                net, shares, sd = run_error(r, prefix)
                measured = r['hw'][prefix]
                per_cycle = [100 * (r['sim'][prefix] - e) / measured for e in r['hw_cycles'][prefix]]
                w.writerow({'run': r['run'], 'board': r['board'], 'scenario': r['scenario'], 'boundary': boundary,
                            'cycles_measured': r['n_hw'], 'cycles_simulated': r['n_sim'],
                            'E_meas_mJ': f'{1e3 * measured:.4f}', 'E_sim_mJ': f"{1e3 * r['sim'][prefix]:.4f}",
                            'error_pct': f'{net:+.3f}', 'share_TX_pct': f"{shares['TX']:+.3f}",
                            'share_RX_pct': f"{shares['RX']:+.3f}", 'share_other_pct': f"{shares['other']:+.3f}",
                            'cycle_sd_mJ': f"{1e3 * r['hw_std'][prefix]:.4f}", 'cycle_sd_pct': f'{sd:.3f}',
                            'cycle_min_pct': f'{min(per_cycle):+.3f}', 'cycle_max_pct': f'{max(per_cycle):+.3f}'})
    print('wrote', path)


def figure_sweep_energy(results, prefix='A'):
    """
    Energy per cycle across the SF, payload and TX power sweeps: measured (solid) next to
    simulated (hatched), stacked by state, one row per board. The label above a pair is the
    error of the docstring. The baseline point is the mean of the three baseline runs.
    """
    name, suffix = BOUNDARIES[prefix]
    fig, grid = plt.subplots(2, 3, figsize=(7, 4.8), sharey='col', sharex='col',
                             gridspec_kw={'width_ratios': [2, 1.1, 1.1]})
    width = 0.38
    plotted = {}
    for axes, letter in zip(grid, ('A', 'B')):
        for ax, (title, points) in zip(axes, SWEEPS):
            top = 0.0
            for x, (label, runs) in enumerate(points):
                g = group(results, runs, letter)
                for dx, source in ((-width / 2 - 0.01, 'hw'), (width / 2 + 0.01, 'sim')):
                    bottom = 0.0
                    for s in ('other', 'RX', 'TX'):
                        value = 1e3 * g[source][f'{prefix}_{s}']
                        ax.bar(x + dx, value, width, bottom=bottom, color=STATE_COLORS[s], edgecolor='white',
                               linewidth=0.8, hatch='////' if source == 'sim' else None)
                        bottom += value
                    top = max(top, bottom)
                hw = sum(g['hw'][f'{prefix}_{s}'] for s in STATES)
                sim = sum(g['sim'][f'{prefix}_{s}'] for s in STATES)
                ax.text(x, 1e3 * max(hw, sim) + 0.015 * ax.get_ylim()[1], f'{100 * (sim - hw) / hw:+.1f}%',
                        ha='center', va='bottom', fontsize=6.5)
                plotted[(title, label, letter)] = (1e3 * hw, 1e3 * sim)
            ax.set_xticks(range(len(points)), [p[0] for p in points])
            ax.set_ylim(0, max(top * 1.13, ax.get_ylim()[1]))
            ax.grid(axis='x', visible=False)
            if letter == 'B':
                ax.set_xlabel(title)
        axes[0].set_title(f'Board {letter}', loc='left')
        axes[0].set_ylabel('Energy per cycle (mJ)')
    # The labels were placed before the final limits were known: put them just above the bars.
    for ax in grid.flat:
        for text in ax.texts:
            x, _ = text.get_position()
            pair = [p.get_y() + p.get_height() for p in ax.patches if abs(p.get_x() + p.get_width() / 2 - x) < 0.3]
            text.set_y(max(pair) + 0.012 * ax.get_ylim()[1])
    handles = [Patch(facecolor=STATE_COLORS[s], label=STATE_LABELS[s]) for s in ('TX', 'RX', 'other')]
    handles += [Patch(facecolor='white', edgecolor='#555555', label='Measured (left bar)'),
                Patch(facecolor='white', edgecolor='#555555', hatch='////', label='Simulated (right bar)')]
    fig.legend(handles=handles, loc='lower center', ncols=5, bbox_to_anchor=(0.5, -0.02), frameon=False, fontsize=7.5)
    fig.tight_layout(rect=(0, 0.05, 1, 1))
    save(fig, f'ping_pong_energy_sweep{suffix}')
    return plotted


def figure_sweep_error(results, prefix='A'):
    """
    The error of the docstring across the sweeps, one row per board. Bars: the shares of the
    states (stacked, can be negative), for the baseline of the three runs pooled. Diamonds: the
    error of every single run, so three at the baseline. Whiskers: +- 1 SD between the cycles of
    that run (often smaller than the marker).
    """
    name, suffix = BOUNDARIES[prefix]
    fig, grid = plt.subplots(2, 3, figsize=(7, 4.6), sharey=True, sharex='col',
                             gridspec_kw={'width_ratios': [2, 1.1, 1.1]})
    plotted = {}
    for axes, letter in zip(grid, ('A', 'B')):
        for ax, (title, points) in zip(axes, SWEEPS):
            for x, (label, runs) in enumerate(points):
                rows = [r for r in results if r['run'] in runs and r['board'] == letter]
                measured = np.mean([r['hw'][prefix] for r in rows])
                pos = neg = 0.0
                for s in STATES:
                    diff = 100 * np.mean([r['sim'][f'{prefix}_{s}'] - r['hw'][f'{prefix}_{s}'] for r in rows]) / measured
                    ax.bar(x, diff, 0.62, bottom=pos if diff >= 0 else neg, color=STATE_COLORS[s],
                           edgecolor='white', linewidth=0.8)
                    if diff >= 0:
                        pos += diff
                    else:
                        neg += diff
                dodge = np.linspace(-0.19, 0.19, len(rows)) if len(rows) > 1 else [0.0]
                for dx, r in zip(dodge, rows):
                    net, _, sd = run_error(r, prefix)
                    ax.errorbar(x + dx, net, yerr=sd, fmt='D', color='#222222', markersize=4.2 if len(rows) == 1 else 3.4,
                                markeredgecolor='white', markeredgewidth=0.7, capsize=2, linewidth=0.9, zorder=4)
                    plotted[(r['run'], letter)] = (net, sd)
            ax.set_xticks(range(len(points)), [p[0] for p in points])
            ax.axhline(0, color='#8c8c8c', linewidth=0.8, zorder=1)
            ax.grid(axis='x', visible=False)
            if letter == 'B':
                ax.set_xlabel(title)
        axes[0].set_title(f'Board {letter}', loc='left')
        axes[0].set_ylabel('Energy error (%)')
    handles = [Patch(facecolor=STATE_COLORS[s], label=f'{STATE_LABELS[s]} share') for s in STATES]
    handles.append(plt.Line2D([], [], marker='D', color='#222222', linestyle='', markeredgecolor='white',
                              label='Run (simulated − measured), ± 1 SD between cycles'))
    fig.legend(handles=handles, loc='lower center', ncols=4, bbox_to_anchor=(0.5, -0.02), frameon=False, fontsize=7.5)
    fig.tight_layout(rect=(0, 0.05, 1, 1))
    save(fig, f'ping_pong_energy_error{suffix}')
    return plotted


def figure_cumulative(results, run='baseline-1', span=2.3, lead=0.1):
    """
    Cumulative energy over the ping pong cycle of the power trace (thesis_graphs.draw_trace), on
    the same time axis, written both under the trace and on its own.

    Time: x = 0 is `lead` seconds before the start of a transmission of board A, on the hardware
    and in the simulation, exactly as in the trace. Nothing else is aligned or stretched, so the
    hardware runs behind the simulation by its unmodelled CPU time further into the cycle. Board
    B's measurement is on its own Joulescope clock, moved onto board A's with scope_offset().
    Energy: counted from that transmission start (x = lead) for both boards, in the above-idle
    boundary (measured minus the board's idle floor, simulated minus radio standby). The cycle of
    board A ends at its next transmission start, 2102 ms later measured and 2099 ms simulated;
    for board B the same window is one period, not its own TX-to-TX cycle.
    Difference: simulated minus measured cumulative energy at the same x, above idle and for the
    whole board (measured as is, simulated plus the profile's board sleep power).
    """
    data = {run: load(run)}
    params, measured, simulated, _ = data[run]
    rows = {r['board']: r for r in results if r['run'] == run}

    def build(with_trace):
        if with_trace:
            fig, axes = plt.subplots(4, 1, figsize=(7, 8.6), sharex=True, gridspec_kw={'height_ratios': [1, 1, 1.15, 0.9]})
            axes[1].sharey(axes[0])
            alignment = draw_trace(axes[:2], data, run, span, lead)
            return fig, axes[2], axes[3], alignment
        fig, axes = plt.subplots(2, 1, figsize=(7, 4.6), sharex=True, gridspec_kw={'height_ratios': [1.15, 0.9]})
        return fig, axes[0], axes[1], None

    summary = {}
    alignment = None
    for with_trace in (True, False):
        fig, ax_e, ax_d, new_alignment = build(with_trace)
        t_hw, t_sim, skews = alignment = new_alignment or alignment
        cycle_end = {}
        for letter in ('A', 'B'):
            _, dark, _ = BOARDS[letter]
            floor = idle_floor(measured[letter])
            t0, watts = binned_power(run, params, letter)
            first = round((t_hw + skews[letter] + lead - t0) / BIN)
            count = round((span - lead) / BIN)
            w = watts[first:first + count].astype(np.float64)
            assert not np.isnan(w).any(), 'samples missing from the capture in the plotted window'
            x = lead + np.arange(count + 1) * BIN
            hw = {'A': np.concatenate(([0], np.cumsum(w - floor))) * BIN, 'E': np.concatenate(([0], np.cumsum(w))) * BIN}
            # The simulated power is a step function: its integral is exact at the steps and
            # linear in between.
            st = np.array([s[0] for s in simulated[letter]]) - t_sim
            sp = np.array([s[1] for s in simulated[letter]])
            sim = {}
            for prefix, shift in (('A', -SIM_STANDBY), ('E', SIM_BOARD)):
                integral = np.concatenate(([0], np.cumsum((sp[:-1] + shift) * np.diff(st))))
                sim[prefix] = np.interp(x, st, integral) - np.interp(lead, st, integral)
            ax_e.plot(x, 1e3 * hw['A'], color=dark, linewidth=1.6, label=f'Board {letter}, measured')
            ax_e.plot(x, 1e3 * sim['A'], color=SIM_TRACE, linewidth=1.1, linestyle='--',
                      label='Simulated' if letter == 'A' else None)
            ax_d.plot(x, 1e3 * (sim['A'] - hw['A']), color=dark, linewidth=1.3, label=f'Board {letter}, above idle')
            ax_d.plot(x, 1e3 * (sim['E'] - hw['E']), color=dark, linewidth=1.1, linestyle=':',
                      label=f'Board {letter}, whole board')
            # Energy of the plotted cycle: every curve over its own cycle of board A.
            if letter == 'A':
                # transmissions() leaves out the TCXO start-up spike 10 ms before the transmission.
                cycle_end['hw'] = [a for a, _ in transmissions(x[:-1], w - floor) if a > lead + 0.5][0]
                sim_tx = st[1:][(sp[1:] > SIM_TX_THRESHOLD) & (sp[:-1] <= SIM_TX_THRESHOLD)]
                cycle_end['sim'] = sim_tx[sim_tx > lead + 0.5][0]
            summary[letter] = {
                'T_hw': cycle_end['hw'] - lead, 'T_sim': cycle_end['sim'] - lead,
                **{f'hw_{k}': float(np.interp(cycle_end['hw'], x, hw[k])) for k in hw},
                **{f'sim_{k}': float(np.interp(cycle_end['sim'], x, sim[k])) for k in sim}}
            end = summary[letter]
            ax_e.annotate(f"Board {letter}: {1e3 * end['hw_A']:.2f} mJ measured, {1e3 * end['sim_A']:.2f} mJ simulated",
                          (0.012, 0.93 if letter == 'A' else 0.83), xycoords='axes fraction', fontsize=8, va='top',
                          color='#222222')
        for ax in (ax_e, ax_d):
            ax.axvline(lead, color='#8c8c8c', linewidth=0.8, linestyle=(0, (1, 2)), zorder=1)
            ax.axvline(cycle_end['hw'], color='#8c8c8c', linewidth=0.8, linestyle=(0, (1, 2)), zorder=1)
        ax_e.set_title('Cumulative energy above idle over the cycle of board A (between the dotted lines)',
                       loc='left', fontsize=10)
        ax_e.set_ylabel('Energy (mJ)')
        ax_e.set_ylim(0, 40)
        ax_e.legend(loc='lower right', frameon=False, fontsize=8)
        ax_d.set_title('Simulated − measured cumulative energy', loc='left', fontsize=10)
        ax_d.set_ylabel('Difference (mJ)')
        ax_d.axhline(0, color='#8c8c8c', linewidth=0.8, zorder=1)
        ax_d.set_ylim(-1.35, 0.6)
        ax_d.legend(loc='lower left', ncols=2, frameon=False, fontsize=8)
        ax_d.set_xlim(0, span)
        ax_d.set_xlabel('Time (s)')
        fig.tight_layout()
        save(fig, f'ping_pong_trace_energy_{run}' if with_trace else f'ping_pong_cumulative_energy_{run}')

    print(f'{run}: cumulative energy of the plotted cycle against the mean of the run (mJ)')
    for letter, end in summary.items():
        r = rows[letter]
        for prefix, (name, _) in BOUNDARIES.items():
            print(f"  board {letter} {name:11s}  measured {1e3 * end[f'hw_{prefix}']:7.3f} (run {1e3 * r['hw'][prefix]:7.3f} "
                  f"± {1e3 * r['hw_std'][prefix]:.3f})  simulated {1e3 * end[f'sim_{prefix}']:7.3f} (run {1e3 * r['sim'][prefix]:7.3f})")
        print(f"  board {letter} cycle  measured {1e3 * end['T_hw']:.3f} ms  simulated {1e3 * end['T_sim']:.3f} ms")
    return summary


if __name__ == '__main__':
    import pickle
    pkl = os.path.join(CACHE, 'energy_results.pkl')
    if '--cached' in sys.argv and os.path.exists(pkl):
        results = pickle.load(open(pkl, 'rb'))
    else:
        results = analyse()
        os.makedirs(CACHE, exist_ok=True)
        pickle.dump(results, open(pkl, 'wb'))
    write_csv(results)
    write_error_csv(results)
    figure_stacked(results)
    figure_cumulative(results)
    for boundary in BOUNDARIES:
        figure_sweep_energy(results, boundary)
        figure_sweep_error(results, boundary)
