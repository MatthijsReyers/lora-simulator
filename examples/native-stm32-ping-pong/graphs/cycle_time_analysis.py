#!/usr/bin/env python3
"""
Is the cycle time error (measured - simulated) of the STM32 ping pong runs related to the radio
settings? Per-cycle timings from the raw Joulescope captures (10 us resolution) instead of the
host-clock UART timestamps, split into the part that is airtime and the part that is not.

    python papers/stm32-ping-pong/cycle_time_analysis.py
"""
import os
import sys

import numpy as np
from scipy import stats

sys.path.insert(0, os.path.dirname(os.path.realpath(__file__)))
from thesis_graphs import (DATA_DIR, TX_THRESHOLD, idle_floor, load, raw_power, transmissions,  # noqa: E402
                           tx_ends, SETTLE)

PAIRED = ['baseline-1', 'baseline-2', 'baseline-3', 'sf8', 'sf9', 'sf10', 'sf11', 'sf12',
          'payload64', 'payload200', 'txpower0', 'txpower7']


def hw_transmissions(run, params, measured, letter):
    """ (start, end) of every transmission of a board after SETTLE, from the raw capture. """
    floor = idle_floor(measured[letter])
    out = []
    for coarse in tx_ends(measured, letter):
        t, p = raw_power(run, params, letter, coarse - 1.6, 1.62)  # the longest transmission (SF12) is 0.83 s
        tx = transmissions(t, p - floor)
        if tx:
            out.append(tx[-1])
    # The 10 ms windows can flag one transmission twice, keep unique starts.
    out = sorted(set(out))
    return np.array([o for i, o in enumerate(out) if i == 0 or o[0] - out[i - 1][0] > 0.5])


def sim_transmissions(steps):
    """ (start, end) of every simulated transmission after SETTLE. """
    out, start = [], None
    for (t, p, _), (_, before, _) in zip(steps[1:], steps):
        if p > TX_THRESHOLD >= before:
            start = t
        elif before > TX_THRESHOLD >= p and start is not None:
            if start > SETTLE:
                out.append((start, t))
            start = None
    return np.array(out)


def steady(periods, tolerance=20.0):
    keep = abs(periods - np.median(periods)) < tolerance
    return periods[keep], int((~keep).sum())


def analyse(run):
    params, measured, simulated, _ = load(run)
    row = {'run': run, **{k: int(params['defines'][k]) for k in ('SPREADING_FACTOR', 'PAYLOAD_LENGTH', 'TX_POWER')}}
    for letter in ('A', 'B'):
        hw = hw_transmissions(run, params, measured, letter)
        sim = sim_transmissions(simulated[letter])
        row[f'toa_hw_{letter}'] = 1e3 * np.median(hw[:, 1] - hw[:, 0])
        row[f'toa_sim_{letter}'] = 1e3 * np.median(sim[:, 1] - sim[:, 0])
        if letter == 'A':  # cycle: TX start to TX start of board A (one Joulescope clock)
            # Steady state only: start-up cycles (both nodes pinging and timing out) can last past
            # SETTLE, in the SF12 simulation one 4555 ms cycle does. Drop any cycle more than
            # 20 ms off the median, in both, and count them.
            periods, row['dropped_hw'] = steady(1e3 * np.diff(hw[:, 0]))
            sim_periods, row['dropped_sim'] = steady(1e3 * np.diff(sim[:, 0]))
            row['cycle_hw'], row['cycle_sd'], row['n'] = periods.mean(), periods.std(ddof=1), len(periods)
            row['cycle_sim'] = sim_periods.mean()
    row['d'] = row['cycle_hw'] - row['cycle_sim']
    row['se'] = row['cycle_sd'] / np.sqrt(row['n'])
    # Airtime per cycle (both packets) and how much of the error that airtime explains.
    row['toa_cycle'] = row['toa_sim_A'] + row['toa_sim_B']
    row['d_toa'] = (row['toa_hw_A'] - row['toa_sim_A']) + (row['toa_hw_B'] - row['toa_sim_B'])
    row['d_rest'] = row['d'] - row['d_toa']
    return row


def slope_test(rows, y, label):
    x = np.array([r['toa_cycle'] for r in rows])
    v = np.array([r[y] for r in rows])
    fit = stats.linregress(x, v)
    ci = stats.t.ppf(0.975, len(x) - 2) * fit.stderr
    rho, p_rho = stats.spearmanr(x, v)
    print(f'  {label:34s} n={len(x):2d}  slope {1e3 * fit.slope:+7.2f} us/ms airtime '
          f'(95% CI {1e3 * (fit.slope - ci):+7.2f} .. {1e3 * (fit.slope + ci):+7.2f}), p={fit.pvalue:.3f}; '
          f'Spearman rho {rho:+.2f} p={p_rho:.3f}')


if __name__ == '__main__':
    rows = [analyse(r) for r in PAIRED if os.path.exists(os.path.join(DATA_DIR, r, 'sim_params.json'))]
    print(f"{'run':11s} {'SF':>2s} {'len':>3s} {'dBm':>3s} {'n':>3s} {'cyc hw':>9s} {'sd':>5s} {'cyc sim':>9s} "
          f"{'d':>7s} {'se':>5s} {'ppm':>6s} | {'ToA A hw/sim':>15s} {'ToA B hw/sim':>15s} | {'d_toa':>6s} {'d_rest':>6s}")
    for r in rows:
        print(f"{r['run']:11s} {r['SPREADING_FACTOR']:2d} {r['PAYLOAD_LENGTH']:3d} {r['TX_POWER']:3d} {r['n']:3d} "
              f"{r['cycle_hw']:9.3f} {r['cycle_sd']:5.3f} {r['cycle_sim']:9.3f} {r['d']:+7.3f} {r['se']:5.3f} "
              f"{1e6 * r['d'] / r['cycle_sim']:+6.0f} | {r['toa_hw_A']:7.2f}/{r['toa_sim_A']:7.2f} "
              f"{r['toa_hw_B']:7.2f}/{r['toa_sim_B']:7.2f} | {r['d_toa']:+6.2f} {r['d_rest']:+6.2f}")

    dropped = {r['run']: (r['dropped_hw'], r['dropped_sim']) for r in rows if r['dropped_hw'] or r['dropped_sim']}
    print(f'\nnon steady-state cycles dropped (hardware, simulated): {dropped}')

    d = np.array([r['d'] for r in rows])
    base = np.array([r['d'] for r in rows if r['run'].startswith('baseline')])
    sd_rep = base.std(ddof=1)
    print(f'\nbaseline replicates: d = {base.mean():+.3f} ms, SD between runs {sd_rep:.3f} ms')
    print(f'all {len(d)} paired runs: d = {d.mean():+.3f} ms, SD {d.std(ddof=1):.3f} ms, '
          f'range {d.min():+.3f} .. {d.max():+.3f} ms; relative {1e6 * min(r["d"] / r["cycle_sim"] for r in rows):+.0f} .. '
          f'{1e6 * max(r["d"] / r["cycle_sim"] for r in rows):+.0f} ppm')

    # 1. Do runs with different settings differ more than repeats of the same setting?
    #    H0: every run has the same error, scattered like the baseline repeats.
    k = len(d)
    chi2 = ((d - d.mean()) ** 2).sum() / sd_rep ** 2
    print(f'\n1. homogeneity vs. replicate scatter: chi2 = {chi2:.1f}, df = {k - 1}, p = {stats.chi2.sf(chi2, k - 1):.3f}')

    # 2. Does the error grow with the airtime the settings produce? H0: slope 0.
    print('\n2. regression on the airtime per cycle (both packets):')
    slope_test(rows, 'd', 'absolute error d [ms]')
    x = np.array([r['toa_cycle'] for r in rows])
    fit = stats.linregress(x, d)
    ci = stats.t.ppf(0.975, k - 2) * fit.stderr
    worst = max(abs(fit.slope - ci), abs(fit.slope + ci)) * (x.max() - x.min())
    print(f'   upper bound (95%) on the error the airtime could explain over the {x.min():.0f}..{x.max():.0f} ms range: '
          f'{worst:.3f} ms ({1e6 * worst / 2100:.0f} ppm of a 2.1 s cycle)')
    rel = np.array([r['d'] / r['cycle_sim'] for r in rows])
    fit_rel = stats.linregress(1 / np.array([r['cycle_sim'] for r in rows]), rel)
    print(f'   relative error vs 1/cycle: R^2 = {fit_rel.rvalue ** 2:.3f}, slope {fit_rel.slope:.3f} ms '
          f'(a constant offset c gives rel = c / cycle)')

    # 3. Factor by factor, against the baseline replicates (Welch t, the noise is the replicate SD).
    print('\n3. each sweep against the baselines:')
    for name, runs in (('SF 8..12', ['sf8', 'sf9', 'sf10', 'sf11', 'sf12']), ('payload 64, 200', ['payload64', 'payload200']),
                       ('TX power 0, 7 dBm', ['txpower0', 'txpower7'])):
        v = np.array([r['d'] for r in rows if r['run'] in runs])
        t_stat, p = stats.ttest_ind(v, base, equal_var=False)
        print(f'   {name:18s} d = {v.mean():+.3f} ms (vs {base.mean():+.3f}), diff {v.mean() - base.mean():+.3f} ms, Welch p = {p:.2f}')

    # 4. Where the error sits: airtime, and the rest of the cycle.
    toa = np.array([r['d_toa'] / 2 for r in rows])
    print(f'\n4. per packet the measured transmission is {toa.mean():+.3f} ms longer ({toa.min():+.3f} .. {toa.max():+.3f}) '
          f'at airtimes of {min(r["toa_sim_A"] for r in rows):.0f}..{max(r["toa_sim_A"] for r in rows):.0f} ms; '
          f'the rest of the cycle {np.mean([r["d_rest"] for r in rows]):+.3f} ms')
