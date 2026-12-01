"""Build and replay a fixed set of small full kernels, with matched options."""
import argparse
from collections import Counter
import json
from pathlib import Path
import subprocess
import sys

from solver.count_bounds.replay import simulate_samples

SHAPES = ((4, 8, 5), (4, 16, 5), (6, 8, 7), (6, 16, 7), (4, 32, 5), (6, 32, 7))


def run(out, height, batch, rounds, mode):
    stem = f'h{height}-b{batch}-r{rounds}-{mode}'
    kernel, ssa = out / f'{stem}.kernel.json', out / f'{stem}.ssa.json'
    args = [sys.executable, 'generate_ssa_kernel.py', '--forest-height', str(height), '--n-nodes',
            str((1 << (height + 1)) - 1), '--batch-size', str(batch), '--rounds', str(rounds),
            '--use-greedy', '--execution-contract', 'graded', '--values-only', '--merge-hash-stages',
            '--index-form', 'mirrored', '--cached-select', 'bits-flow', '--select-bit-source', 'path']
    if mode == 'twobit':
        args += ['--transform', 'two-bit-path']
    elif mode == 'packet':
        args += ['--shallow-packet-groups', str(batch // 8)]
    args += ['--validate', '--output-json', str(ssa), '--save-kernel', str(kernel), '-q']
    process = subprocess.run(args, capture_output=True, text=True)
    (out / f'{stem}.log').write_text(process.stdout + process.stderr)
    if process.returncode:
        last = process.stderr.strip().splitlines()[-1] if process.stderr.strip() else 'no error output'
        if mode == 'packet' and 'shallow packets require 31 tree nodes, 32 index words' in last:
            return {'status': 'refused', 'last_error': last}
        raise RuntimeError(f'{stem}: build failed: {last}')
    if 'PROVED' not in process.stdout or 'PASSED (values only)' not in process.stdout:
        raise RuntimeError(f'{stem}: missing dataflow or reference validation')
    tape = json.loads(kernel.read_text())
    if any(slot[0] in ('jump', 'jump_indirect', 'cond_jump', 'cond_jump_rel', 'halt')
           for bundle in tape['instrs'] for slot in bundle.get('flow', ())):
        raise RuntimeError(f'{stem}: static issue counts require straight-line control')
    measurement = simulate_samples(tape)
    slots = Counter(e for bundle in tape['instrs'] for e, ops in bundle.items() for _ in ops)
    return {'status': 'ok', 'cycles': measurement['cycles'], 'score_kind': measurement['score_kind'],
            'samples': measurement['samples'], 'slots': dict(slots),
            'dataflow_proved': 'PROVED' in process.stdout, 'reference_passed': 'PASSED (values only)' in process.stdout,
            'kernel': kernel.name, 'ssa': ssa.name}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--out', type=Path, required=True)
    args = parser.parse_args()
    out = args.out.resolve()
    out.mkdir(parents=True, exist_ok=True)
    rows = {}
    for height, batch, rounds in SHAPES:
        for mode in ('base', 'twobit', 'packet'):
            key = f'h{height}-b{batch}-r{rounds}-{mode}'
            rows[key] = run(out, height, batch, rounds, mode)
            print(key, rows[key]['status'], rows[key].get('cycles'), flush=True)
    (out / 'report.json').write_text(json.dumps(rows, indent=2) + '\n')


if __name__ == '__main__':
    main()
