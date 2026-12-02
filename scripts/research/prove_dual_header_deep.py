"""Check the cloned dual-header diagnostic by composing two arm proofs."""
import argparse
import importlib.util
import json
from pathlib import Path

from verification.kernel_dataflow import _check, _WrittenMemory
from verification.memory_alias import AliasTerms
from verification.ssa_equivalence import Layout, _check_in_layout


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument('directory', type=Path)
    args = ap.parse_args()
    d = args.directory
    read = lambda p: json.loads((d / p).read_text())
    module_path = Path(__file__).resolve().parents[2] / 'docs/research/adaptive-retiming/region_machine.py'
    spec = importlib.util.spec_from_file_location('region_machine', module_path)
    region = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(region)
    portable = read('portable.ssa.json')
    dual = read('dual.kernel.json')['instrs']
    arms = {h: (read(f'{h}.kernel.json')['instrs'], read(f'{h}.ssa.json')) for h in (7, 8)}
    seven, eight = arms[7][0], arms[8][0]
    target = 4 + len(eight) + 1
    end = target + len(seven)
    guard = [{'load': [['const', 1534, 4], ['const', 1535, 7]]},
             {'load': [['load', 1534, 1534]]},
             {'alu': [['==', 1534, 1534, 1535]]},
             {'flow': [['cond_jump', 1534, target]]}]
    if dual != guard + eight + [{'flow': [['jump', end]]}] + seven:
        raise ValueError('dual image does not contain the checked guard and unchanged arms')
    for header in (7, 8):
        code, sched = arms[header]
        # Reconstruct all physical slot reads and writes, including vector lanes.
        # region.load also rejects PC transfer, pause and halt inside an arm.
        _, _, slots, _ = region.load(d / f'{header}.kernel.json', d / f'{header}.ssa.json')
        if any(len(ops) > region.CAP.get(engine, 0) for bundle in code for engine, ops in bundle.items()):
            raise ValueError('arm exceeds an engine issue capacity')
        if any(word >= 1534 or word < 0 for slot in slots.values()
               for word in (*slot['reads'], *slot['writes'])):
            raise ValueError('guard overlaps arm scratch')
        index = header + 2047
        values = index + 256
        memory_header = (16, 2047, 256, 10, header, index, values) + ((values + 256,) if header == 8 else ())
        terms = AliasTerms()
        machine = _check(code, sched, terms, _WrittenMemory(terms, memory_header),
                         _WrittenMemory(terms, memory_header))
        if not machine.ok or machine.unproven_bool_conds:
            raise ValueError(f'{header}-word arm failed machine-to-SSA proof: {machine}')
        layout = Layout.from_params(16, 256, 10, upstream=header == 7)
        equivalent = _check_in_layout(portable, sched, layout, True, 4, 0, 20000, 4000,
                                      temporal_memory=True)
        if equivalent.verdict != 'proved':
            raise ValueError(f'{header}-word arm equivalence was {equivalent.verdict}')
        print(f'{header}-word arm: machine-to-SSA and temporal SSA equivalence PROVED', flush=True)
    print('Guard dispatches on header word 4, and neither arm uses guard scratch; composition holds '
          'for benchmark headers and zero initial indices, assuming portable reference correctness.')


if __name__ == '__main__':
    main()
