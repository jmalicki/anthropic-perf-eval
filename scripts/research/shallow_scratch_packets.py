"""Build and audit a mixed terminal D3/D4 native packet provider."""

import argparse
from collections import Counter
import json
from pathlib import Path
import random

import problem
from generate_ssa_kernel import save_kernel_to_json
from kernel_build_args import args_to_build_kwargs
from scripts.address_forms_producer import match_sites, materialise
from scripts.inspect_schedule import Schedule
from scripts.verify_address_execution_contracts import PLAN
from solver.emission_plan import expand_plan
from upstream.tests import frozen_problem


ENGINES = tuple(engine for engine in problem.SLOT_LIMITS if engine != "debug")


def issue_counts(engines):
    counts = Counter(engines)
    return {engine: counts[engine] for engine in ENGINES} | {
        "arithmetic": counts["alu"] + problem.VLEN * counts["valu"]
    }


def report_schedule(source, instrs, groups):
    model = Schedule(source, instrs)
    local = Counter()
    for i, row in enumerate(model.lowered):
        owner = model.ssa[model.owner[i][0]]
        tag = owner.get("region") or {}
        phase = (owner.get("source_info") or {}).get("phase")
        if tag.get("round") in (14, 15) and (
            tag.get("group") in groups or tag.get("group") is None
        ) and phase in {"tree_access", "xor"}:
            local[tag.get("round"), tag.get("group"), row["engine"], row["slot"][0]] += 1
    return [
        [rnd, group, engine, opcode, count]
        for (rnd, group, engine, opcode), count in sorted(
            local.items(), key=lambda entry: tuple(str(k) for k in entry[0])
        )
    ]


def build(out, header, groups, fma_leaves, const_policy, groups_in_flight):
    import scheduler_rs

    plan = json.loads(PLAN.read_text())
    emission = expand_plan(plan, 16, 32, 10)
    options = dict(plan["build_options"], execution_contract="graded")
    options["greedy_const_policy"] = const_policy
    if groups_in_flight is not None:
        options["greedy_groups_in_flight"] = groups_in_flight
    if header:
        options["deep_pointer_mode"] = "window"
    label = str(header or "portable")
    label += f"-{','.join(map(str, groups))}-fma{fma_leaves}"
    if const_policy != "default":
        label += "-" + const_policy
    if groups_in_flight is not None:
        label += f"-in-flight{groups_in_flight}"

    def compile_graph(path):
        kwargs = args_to_build_kwargs(
            emission_plan=emission, output_json=str(path), use_git_sha=False, **options
        )
        return scheduler_rs.build_tick_tock_kernel_ssa(
            **(kwargs | {"verbose": False}),
            _deep_pointer_research_header=header,
            _shallow_scratch_groups=groups,
            _shallow_scratch_fma_leaves=fma_leaves,
        )

    before = out / f"{label}.before.ssa.json"
    compile_graph(before)
    graph = json.loads(before.read_text())
    sites = sorted(match_sites(graph), key=lambda site: site["region"]["group"])
    encoding = {
        str(site["address"]): form for site, form in zip(sites, "aa" + "b" * 30, strict=True)
    }
    options.update(materialise(encoding, graph))
    schedule = out / f"{label}.ssa.json"
    instrs, stats = compile_graph(schedule)
    if stats["budget_exceeded"]:
        raise ValueError(f"{label} exceeds the machine scratch budget")
    save_kernel_to_json(instrs, str(out / f"{label}.kernel.json"), 10, 256, 16, 123)
    return instrs, {
        "label": label,
        "bundles": len(instrs),
        "peak_scratch": stats["peak_live"],
        "work": issue_counts(engine for bundle in instrs for engine, ops in bundle.items() for _ in ops),
        "terminal_cone_slots": report_schedule(json.loads(schedule.read_text()), instrs, groups),
    }


def replay(instrs, header, groups, cases):
    reports = []
    for abi, model in ((7, frozen_problem), (8, problem)):
        if header and header != abi:
            continue
        edges = set()
        for seed in range(cases):
            rng = random.Random(seed)
            tree = model.Tree(10, [rng.getrandbits(32) for _ in range(2047)])
            inputs = model.Input([0] * 256, [rng.getrandbits(32) for _ in range(256)], 16)
            initial = model.build_mem_image(tree, inputs)
            indices, values = initial[5:7]
            for word in range(values + 256, len(initial)):
                initial[word] = rng.getrandbits(32)
            trace = {}
            expected = list(model.reference_kernel2(initial.copy(), trace))[-1]
            machine = model.Machine(initial, instrs, model.DebugInfo({}), n_cores=1)
            machine.enable_pause = machine.enable_debug = False
            machine.run()
            if (machine.mem[:indices] != initial[:indices]
                    or machine.mem[values:values + 256] != expected[values:values + 256]
                    or machine.mem[values + 256:] != initial[values + 256:]):
                raise ValueError(f"wrong values or protected frame for {abi=}, {seed=}")
            if machine.cycle != len(instrs):
                raise ValueError("the native selector arm must execute straight through")
            for group in groups:
                for lane in range(problem.VLEN):
                    item = group * problem.VLEN + lane
                    edges.add((trace[14, item, "idx"] - 7, trace[15, item, "idx"] - 15))
        if groups and cases >= 16 and len(edges) != 16:
            raise ValueError(f"incomplete branch coverage for layout {abi}: {edges}")
        reports.append({"header": abi, "cases": cases, "d3_d4_edges": sorted(edges)})
    return reports


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--header", type=int, choices=(7, 8))
    parser.add_argument("--groups", type=int, nargs="*", default=[])
    parser.add_argument("--fma-leaves", type=int, choices=range(13), default=0)
    parser.add_argument("--const-policy", choices=("default", "alu-first", "alu-when-load-full"),
                        default="default")
    parser.add_argument("--groups-in-flight", type=int)
    parser.add_argument("--cases", type=int, default=16)
    parser.add_argument("--prove-ssa", action="store_true")
    args = parser.parse_args()
    args.out.mkdir(parents=True, exist_ok=True)
    instrs, report = build(args.out, args.header, args.groups, args.fma_leaves,
                           args.const_policy, args.groups_in_flight)
    report["replay"] = replay(instrs, args.header, args.groups, args.cases)
    if args.prove_ssa:
        from scripts.research.prove_woven_native import proof

        source = json.loads((args.out / (report["label"] + ".ssa.json")).read_text())
        layouts = [args.header] if args.header else [7, 8]
        for header in layouts:
            proof(instrs, source, header)
        report["machine_to_ssa_proved"] = layouts
    (args.out / (report["label"] + ".report.json")).write_text(json.dumps(report, indent=2) + "\n")
    print(json.dumps({k: v for k, v in report.items() if k != "terminal_cone_slots"}, indent=2))


if __name__ == "__main__":
    main()
