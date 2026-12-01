"""Build the scoped 895-plan dual-header deep-pointer diagnostic.

Requires the optional Window7/8 packet-reuse guard from this research branch.
Reports observed execution samples separately from static footprint.
"""
import argparse
from collections import Counter
import json
from pathlib import Path
import random

import problem
import scheduler_rs
from upstream.tests import frozen_problem
from generate_ssa_kernel import save_kernel_to_json
from kernel_build_args import args_to_build_kwargs
from scripts.address_forms_producer import match_sites, materialise
from solver.emission_plan import expand_plan


def build(out, plan, header):
    options = dict(plan['build_options'], execution_contract='graded',
                   deep_pointer_mode='window' if header else 'window-flow')
    emission = expand_plan(plan, 16, 32, 10)
    def compile_graph(options, path):
        kwargs = args_to_build_kwargs(emission_plan=emission, output_json=str(path),
                                      use_git_sha=False, **options)
        return scheduler_rs.build_tick_tock_kernel_ssa(**(kwargs | {'verbose': False}),
                                                        _deep_pointer_research_header=header)
    label = str(header or 'portable')
    baseline = out / f'{label}.baseline.ssa.json'
    compile_graph(options, baseline)
    graph = json.loads(baseline.read_text())
    sites = sorted(match_sites(graph), key=lambda site: site['region']['group'])
    encoding = {str(site['address']): form for site, form in zip(sites, 'aa' + 'b' * 30, strict=True)}
    options.update(materialise(encoding, graph))
    schedule = out / f'{label}.ssa.json'
    instrs, stats = compile_graph(options, schedule)
    if stats['budget_exceeded']:
        raise ValueError(f'{label} exceeds scratch budget')
    save_kernel_to_json(instrs, str(out / f'{label}.kernel.json'), 10, 256, 16, 123)
    return instrs, stats, json.loads(schedule.read_text())


def evaluate(instrs, model, seed):
    random.seed(seed)
    tree = model.Tree.generate(10)
    inputs = model.Input.generate(tree, 256, 16)
    memory = model.build_mem_image(tree, inputs)
    expected = list(model.reference_kernel2(memory.copy()))[-1]
    machine = model.Machine(memory, instrs, model.DebugInfo({}), n_cores=model.N_CORES)
    machine.enable_pause = machine.enable_debug = False
    machine.run()
    indices, values = memory[5:7]
    if (machine.mem[values:values + 256] != expected[values:values + 256]
            or machine.mem[:indices] != expected[:indices]
            or machine.mem[values + 256:] != expected[values + 256:]):
        raise ValueError(f'{model.__name__} seed {seed}: output or values-only frame differs')
    return machine.cycle


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument('--out', required=True, type=Path)
    args = ap.parse_args()
    args.out.mkdir(parents=True, exist_ok=True)
    plan = json.loads(Path('docs/studies/stage1-portable-address-902-plan.json').read_text())
    results = {h: build(args.out, plan, h) for h in (None, 7, 8)}
    seven, eight = results[7][0], results[8][0]
    if any(results[h][2]['max_addr'] >= 1534 for h in (7, 8)):
        raise ValueError('two scratch words required for entry guard')
    # Scratch 1534/1535 are outside both arms' verified allocations.
    start_seven = 4 + len(eight) + 1
    end = start_seven + len(seven)
    guard = [{'load': [('const', 1534, 4), ('const', 1535, 7)]},
             {'load': [('load', 1534, 1534)]},
             {'alu': [('==', 1534, 1534, 1535)]},
             {'flow': [('cond_jump', 1534, start_seven)]}]
    dual = guard + eight + [{'flow': [('jump', end)]}] + seven
    save_kernel_to_json(dual, str(args.out / 'dual.kernel.json'), 10, 256, 16, 123)
    measurements = {str(h): [{'seed': seed, 'cycles': evaluate(dual, model, seed)}
                             for seed in (123, 9241)]
                    for h, model in ((7, frozen_problem), (8, problem))}
    counts = {}
    for h in (None, 7, 8):
        instrs, stats, _ = results[h]
        slots = Counter(engine for bundle in instrs for engine, ops in bundle.items() for _ in ops)
        counts[str(h or 'portable')] = {'scheduled': stats['cycles'], 'peak_scratch': stats['peak_live'],
                                        'slots': dict(slots)}
    report = {'scope': 'sampled observations; not an all-input or optimality proof',
              'static_bundles': len(dual), 'samples_by_tree_base': measurements, 'arms': counts}
    (args.out / 'report.json').write_text(json.dumps(report, indent=2) + '\n')
    print(json.dumps(report, indent=2))


if __name__ == '__main__':
    main()
