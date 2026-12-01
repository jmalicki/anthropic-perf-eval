"""Attribute witnessed arithmetic lanes to compiler SSA phases and rounds.

This is an emitted-work census, not a lower bound or a public-program role match.
"""
import argparse
from collections import Counter
import importlib.util
import json
import re
from pathlib import Path


def resolve(kernel_path, schedule_path):
    """Yield (machine key, lanes, SSA node or None, origin) for every ALU/VALU slot."""
    module_path = Path(__file__).resolve().parents[1] / 'docs/research/adaptive-retiming/region_machine.py'
    spec = importlib.util.spec_from_file_location('region_machine', module_path)
    region = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(region)
    _, machine, source, split = region.load(kernel_path, schedule_path)
    schedule = json.loads(schedule_path.read_text())
    ssa = {row['id']: row for row in schedule['ssa_ops']}
    addresses = {}
    for name, address in schedule['vreg_to_addr'].items():
        match = re.fullmatch(r'VReg \{ id: (\d+), width: (Scalar|Vector) \}', name)
        if match:
            addresses[(int(match[1]), match[2])] = address
    lookup = {}
    for node in ssa.values():
        match = re.fullmatch(r'v(\d+)_([vs])', node.get('dest') or '')
        if not match or str(node['id']) in schedule['shifted_alu_cycles']:
            continue
        width = 'Vector' if match[2] == 'v' else 'Scalar'
        base = addresses.get((int(match[1]), width))
        if base is not None:
            for lane in range(8 if width == 'Vector' else 1):
                lookup.setdefault((node['cycle'], base + lane, node['opcode']), []).append((node, lane))
    for key in machine:
        _, engine, slot = key
        if engine not in ('alu', 'valu'):
            continue
        lanes = 1 if engine == 'alu' else 8
        record = source[key]
        def physical_matches(node, lane):
            destination = re.fullmatch(r'v(\d+)_([vs])', node.get('dest') or '')
            if not destination:
                return False
            out_width = 'Vector' if destination[2] == 'v' else 'Scalar'
            base = addresses.get((int(destination[1]), out_width))
            if base is None or base + lane != slot[1] or node['opcode'] != slot[0]:
                return False
            operands = []
            for src in node.get('srcs', []):
                if set(src) != {'VReg'}:
                    return False
                reg = src['VReg']
                width = reg['width'].capitalize()
                address = addresses.get((reg['id'], width))
                if address is None:
                    return False
                operands.append(address + (lane if width == 'Vector' else 0))
            return operands == list(slot[2:])

        if key in split:
            node = ssa[split[key][0]]
            origin = 'verified_split_lane'
        else:
            node = ssa.get(record['id'])
            origin = 'scheduler_id'
            if node is not None and (node['cycle'] != key[0] or node['engine'] != engine or not physical_matches(node, 0)):
                node = None
        if node is None and engine == 'alu':
            matches = lookup.get((key[0], slot[1], slot[0]), [])
            if len(matches) == 1:
                candidate, lane = matches[0]
                if physical_matches(candidate, lane):
                    node, origin = candidate, 'ordered_physical_match'
        yield key, lanes, node, origin


def lane_sources(kernel_path, schedule_path):
    """Map (cycle, engine, slot tuple, lane) to (SSA phase, round, SSA id, region kind) per arithmetic lane."""
    out = {}
    for (cycle, engine, slot), lanes, node, _ in resolve(kernel_path, schedule_path):
        info = (node or {}).get('source_info') or {}
        region = (node or {}).get('region') or {}
        value = (info.get('phase') or 'unclassified', info.get('round'), node['id'],
                 region.get('kind')) if node else None
        for lane in range(lanes):
            out[(cycle, engine, slot, lane)] = value
    return out


def census(kernel_path, schedule_path):
    phases = Counter()
    rounds = Counter()
    branch = Counter()
    special = Counter()
    unresolved = Counter()
    origins = Counter()
    for key, lanes, node, origin in resolve(kernel_path, schedule_path):
        engine, slot = key[1], key[2]
        if node is None:
            unresolved[(engine, slot[0])] += lanes
            continue
        info = node.get('source_info') or {}
        phase = info.get('phase') or 'unclassified'
        round_id = info.get('round')
        phases[phase] += lanes
        rounds[(round_id, phase)] += lanes
        origins[origin] += lanes
        if slot[0] in ('multiply_add', 'vbroadcast'):
            special[(slot[0], round_id, phase, node.get('var_type'))] += lanes
        if phase == 'branch':
            branch[(round_id, slot[0])] += lanes
    def records(counter, names):
        return [dict(zip(names, key if isinstance(key, tuple) else (key,))) | {'lanes': val}
                for key, val in sorted(counter.items(), key=lambda item: str(item[0]))]
    return {'total_arithmetic_lanes': sum(phases.values()) + sum(unresolved.values()),
            'phases': records(phases, ('phase',)), 'rounds': records(rounds, ('round', 'phase')),
            'branch_opcodes': records(branch, ('round', 'opcode')),
            'special_opcodes': records(special, ('opcode', 'round', 'phase', 'var_type')),
            'origins': records(origins, ('method',)), 'unresolved': records(unresolved, ('engine', 'opcode'))}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('kernel', type=Path)
    parser.add_argument('schedule', type=Path)
    args = parser.parse_args()
    print(json.dumps(census(args.kernel, args.schedule), indent=2))


if __name__ == '__main__':
    main()
