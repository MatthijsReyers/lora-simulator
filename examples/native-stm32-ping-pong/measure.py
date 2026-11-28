#!/usr/bin/env python3
"""
Simulator half of the hardware vs. simulator measurements of the STM32 ping pong firmware.

Runs the main.c found in a measurement run directory (the exact file that was flashed to the
boards) for the duration of the hardware run, and writes next to the hardware data:

    sim_uart.log                     what the firmware printed
    sim_packets_node_<ID>.csv        the radio's packet log of each node
    sim_power_events_node_<ID>.csv   the radio's power events of each node (time, power, energy)
    sim_params.json                  how the simulation was set up and a summary of the result

The simulated nodes get the chip IDs of the real boards (the [XXXX] prefix in the hardware UART
logs), because the firmware derives its receive timeout from the ID.

Usage (from the repository root, one run per process):
    python examples/native-stm32-ping-pong/measure.py <run-dir> [--duration S] [--ids E895 E896]
"""
import argparse, ctypes, glob, hashlib, json, os, re, subprocess, sys

sys.path.append('.')

FIRMWARE_DIR = os.path.join(os.path.dirname(os.path.realpath(__file__)), 'firmware')
DISTANCE = 1.0  # meters between the boards


def board_ids(run_dir: str) -> list[str]:
    """ The IDs the boards printed in the hardware UART logs, one per log, ordered by file name. """
    ids = []
    for log in sorted(glob.glob(os.path.join(run_dir, 'uart_*.log'))):
        with open(log, errors='replace') as f:
            match = re.search(r'\[([0-9A-F]{4})\]', f.read())
        if match and match.group(1) not in ids:
            ids.append(match.group(1))
    return ids


def summarize(uart_log: str, ids: list[str]) -> dict:
    """ Count what happened from the firmware's own log. """
    lines = [l for l in uart_log.splitlines() if l.startswith('[')]
    per_node = {}
    for node_id in ids:
        own = [l for l in lines if l.startswith(f'[{node_id}]')]
        per_node[node_id] = {
            'received_ping': sum('received PING' in l for l in own),
            'received_pong': sum('received PONG' in l for l in own),
            'heard_nothing': sum('heard nothing' in l for l in own),
        }
    return per_node


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('run_dir')
    parser.add_argument('--duration', type=float, help='seconds, default: taken from params.json')
    parser.add_argument('--ids', nargs='+', help='chip IDs of the nodes (hex), default: taken from uart_*.log')
    args = parser.parse_args()

    main_file = os.path.join(args.run_dir, 'main.c')
    with open(main_file, 'rb') as f:
        main_sha256 = hashlib.sha256(f.read()).hexdigest()

    duration = args.duration
    if duration is None:
        with open(os.path.join(args.run_dir, 'params.json')) as f:
            params = json.load(f)
        duration = next(params[k] for k in ('duration_requested_s', 'duration_s', 'duration') if k in params)
    ids = [i.upper() for i in (args.ids or board_ids(args.run_dir))]
    assert ids, 'No board IDs: pass --ids or put the hardware uart_*.log files in the run directory'

    # Everything the firmware prints goes to sim_uart.log, our own messages go to stderr.
    uart_path = os.path.join(args.run_dir, 'sim_uart.log')
    sys.stdout.flush()
    os.dup2(os.open(uart_path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o644), 1)

    from simulator.environment import simulation_env as sim
    from simulator.native_node.stm32_node import STM32Node
    from simulator.lora.radio_power_profile import NucleoWL55PowerProfile

    class LineNode(STM32Node):
        """ Writes what the firmware prints a whole line at a time, so lines of nodes printing at
        the same moment do not get mixed up (on the hardware every board has its own log). """
        line = ''

        def on_uart_putchar(self, uart_interface: int, char: str) -> None:
            self.line += char
            if char == '\n':
                sys.stdout.write(self.line)
                self.line = ''

    nodes = {
        node_id: LineNode(
            main_file,
            include_dirs=[FIRMWARE_DIR],
            position=(i * DISTANCE, 0.0),
            uid=(int(node_id, 16), 0, 0),
            # The firmware runs the low-power PA tuned for 14 dBm with a 200 us ramp.
            radio_power_profile=NucleoWL55PowerProfile(tx_setup='lp_14dbm'),
        )
        for i, node_id in enumerate(ids)
    }

    sim.run(duration)
    sys.stdout.flush()  # the firmware's output comes through STM32Node.on_uart_putchar()
    ctypes.CDLL(None).fflush(None)

    for node_id, node in nodes.items():
        node.radio.packets_log.to_csv(os.path.join(args.run_dir, f'sim_packets_node_{node_id}.csv'), index=False)
        node.radio.power_consumer.events.to_csv(os.path.join(args.run_dir, f'sim_power_events_node_{node_id}.csv'), index=False)

    with open(uart_path) as f:
        summary = summarize(f.read(), ids)

    repo = os.path.dirname(os.path.realpath(__file__))
    git = lambda *a: subprocess.run(['git', '-C', repo, *a], capture_output=True, text=True).stdout.strip()
    with open(os.path.join(args.run_dir, 'sim_params.json'), 'w') as f:
        json.dump({
            'duration_s': duration,
            'main_c_sha256': main_sha256,
            'node_ids': ids,
            'node_positions_m': {node_id: [i * DISTANCE, 0.0] for i, node_id in enumerate(ids)},
            'simulator_git_commit': git('rev-parse', 'HEAD'),
            'simulator_git_dirty': bool(git('status', '--porcelain', '--untracked-files=no')),
            'power_profile': "NucleoWL55PowerProfile(tx_setup='lp_14dbm')",
            'power_events_note': 'Radio only, as a delta over the radio being asleep. The MCU and '
                                 'the rest of the board are not part of the simulated power.',
            'boot_note': 'All simulated nodes boot at t = 0.',
            'firmware_log_summary': summary,
        }, f, indent=2)
        f.write('\n')

    print(json.dumps(summary), file=sys.stderr)
