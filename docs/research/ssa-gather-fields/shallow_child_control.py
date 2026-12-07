"""Generate and check a two-site ordinary compiler control for child selection."""

import argparse
from collections import Counter
from copy import deepcopy
from hashlib import sha256
import inspect
import json
from pathlib import Path
import random

PLAN = Path("docs/studies/stage1-graded-888-plan.json")
SITES = ((4, 1, 2), (15, 0, 2))
SEEDS = (123, 9241)


def build(output):
    from generate_ssa_kernel import save_kernel_to_json
    from kernel_build_args import args_to_build_kwargs
    from scheduler_rs import build_tick_tock_kernel_ssa

    from solver.emission_plan import expand_plan

    plan = json.loads(PLAN.read_bytes())
    height, groups, rounds = (plan[key] for key in ("forest_height", "groups", "rounds"))
    batch = 8 * groups
    opts = plan["build_options"] | dict(
        forest_height=height,
        batch_size=batch,
        rounds=rounds,
        address_forms={f"r3.g{i}": form for i, form in enumerate(plan["incumbent"]["address_encoding"])},
        packet_strided_selects=[*plan["build_options"]["packet_strided_selects"], *SITES],
    )
    output.mkdir(exist_ok=True)
    kwargs = args_to_build_kwargs(
        emission_plan=expand_plan(plan, rounds, groups, height),
        output_json=str(output / "ssa.json"),
        use_git_sha=False,
        **opts,
    )
    supported = inspect.signature(build_tick_tock_kernel_ssa).parameters
    unsupported = {k for k, v in kwargs.items() if k not in supported and v not in (None, False, [], {})}
    if unsupported:
        raise ValueError(f"unsupported source options: {sorted(unsupported)}")
    tape, _ = build_tick_tock_kernel_ssa(**({k: v for k, v in kwargs.items() if k in supported} | {"verbose": True}))
    save_kernel_to_json(tape, output / "kernel.json", height, batch, rounds, 123, memory_contract="graded")


def arm_swap(schedule, kernel):
    from discover import Index, destination, register
    from packed_placement import Physical, require

    from verification.kernel_dataflow import normalize_ssa_placement

    index = Index(normalize_ssa_placement(schedule))
    fields = {
        destination(op)
        for op in index.ops
        if op["opcode"] == "vload"
        and (op.get("source_info") or {}).get("round") == 14
        and op["source_info"].get("group") == 0
    }
    require(len(fields) == 8, "target does not have eight packet loads")
    (chosen,) = (
        op
        for op in index.ops
        if op["opcode"] == "demanded_packet_select"
        and op["srcs"][-1]["Imm"] == 0
        and all(register(port) in fields for port in op["srcs"][1:-1])
    )
    binding = Physical(schedule, kernel["instrs"])
    tick, engine, slot = binding.refs[chosen["id"]]
    bad = deepcopy(kernel)
    instruction = bad["instrs"][tick][engine][slot]
    require(engine == "flow" and len(instruction) == 5 and instruction[0] == "vselect", "wrong physical child select")
    instruction[-2:] = instruction[-2:][::-1]
    return bad, {"ssa_id": chosen["id"], "tick": tick, "engine": engine, "slot": slot}


def check_swap(good, bad):
    import problem
    from packed_placement import require

    from upstream.tests import frozen_problem

    def run(abi, words, kernel):
        tape = [{e: [tuple(slot) for slot in slots] for e, slots in bundle.items()} for bundle in kernel["instrs"]]
        machine = abi.Machine(words, tape, abi.DebugInfo(scratch_map={}), n_cores=abi.N_CORES)
        machine.enable_pause = machine.enable_debug = False
        machine.run()
        return machine.mem

    result = []
    state = random.getstate()
    try:
        for abi in (problem, frozen_problem):
            for seed in SEEDS:
                random.seed(seed)
                tree = abi.Tree.generate(good["forest_height"])
                sample = abi.Input.generate(tree, good["batch_size"], good["rounds"])
                words = abi.build_mem_image(tree, sample)
                left, right = run(abi, words, good), run(abi, words, bad)
                start = words[6]
                diffs = [i - start for i, (a, b) in enumerate(zip(left, right, strict=True)) if a != b]
                require(diffs == [0, 2, 4, 6], "wrong-arm control did not separate the expected output lanes")
                result.append({"abi": abi.__name__, "seed": seed, "changed_value_lanes": diffs})
    finally:
        random.setstate(state)
    return result


def memory_events(original, control):
    """Check each ordered symbolic memory read and write before replay."""
    import numpy as np
    from packed_placement import require

    from verification.kernel_dataflow import normalize_ssa_placement, ssa_values
    from verification.ssa_equivalence import Layout, NormTerms, _TemporalMemory, recorded_shape

    class Trace(_TemporalMemory):
        def __init__(self, terms):
            super().__init__(terms)
            self.read_events = []
            self.store_events = []

        def load(self, address):
            self.read_events.append(address)
            return super().load(address)

        def store(self, address, value):
            self.store_events.append((address, value))
            super().store(address, value)

    shape = recorded_shape(original)
    require(shape is not None and shape == recorded_shape(control), "incompatible source shapes")
    left, right = map(normalize_ssa_placement, (original, control))
    result = []
    for upstream in (False, True):
        layout = Layout.from_params(*shape, upstream=upstream)
        terms = NormTerms(layout, np.empty((0, layout.mem_size), dtype=np.uint64), temporal_memory=True)
        a, b = Trace(terms), Trace(terms)
        ssa_values(left, terms, a)
        ssa_values(right, terms, b)
        require(not terms.traps, "ordered memory audit did not establish trap-free execution")
        require(a.read_events == b.read_events, "ordered load address terms differ")
        require(a.store_events == b.store_events, "ordered store address or value terms differ")
        result.append(
            {
                "header_words": layout.forest_p,
                "load_word_addresses": len(a.read_events),
                "store_word_address_values": len(a.store_events),
                "conditional_store_words": sum(terms.const_value(address) is None for address, _ in a.store_events),
            }
        )
    return result


def check(source, candidate):
    from packed_placement import require

    from scripts.memory_contract_report import report
    from solver.count_bounds.replay import simulate_samples
    from verification.kernel_dataflow import check as verify_dataflow
    from verification.kernel_dataflow import format_report
    from verification.ssa_equivalence import check_temporal_equivalence

    orig, control = (json.loads((folder / "ssa.json").read_bytes()) for folder in (source, candidate))
    base, kernel = (json.loads((folder / "kernel.json").read_bytes()) for folder in (source, candidate))
    native = verify_dataflow(kernel, control)
    require(native.ok, format_report(native))
    frame = report(candidate / "kernel.json", layouts="all")
    require(frame["ok"], str(frame["violations"]))
    proofs = check_temporal_equivalence(orig, control, samples=2, timeout_ms=100)
    require(all(p.ok for p in proofs), "\n".join(str(p.unproved[:3]) for p in proofs))
    bad, negative = arm_swap(control, kernel)

    def cost(tape):
        counts = Counter(e for bundle in tape["instrs"] for e, slots in bundle.items() for _ in slots)
        return {"cycles": len(tape["instrs"]), "arithmetic": counts["alu"] + 8 * counts["valu"], "issues": counts}

    return {
        "source": cost(base),
        "control": cost(kernel),
        "control_ssa_sha256": sha256((candidate / "ssa.json").read_bytes()).hexdigest(),
        "control_instruction_sha256": sha256(json.dumps(kernel["instrs"], separators=(",", ":")).encode()).hexdigest(),
        "physical": simulate_samples(kernel, seeds=SEEDS),
        "ordered_memory": memory_events(orig, control),
        "temporal": [
            {"header_words": p.layout.forest_p, "proved_words": p.proved_words, "z3_queries": p.stats.queries}
            for p in proofs
        ],
        "arm_swap": negative | {"counterexamples": check_swap(kernel, bad)},
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    modes = parser.add_subparsers(dest="mode", required=True)
    modes.add_parser("build").add_argument("output", type=Path)
    check_args = modes.add_parser("check")
    check_args.add_argument("source", type=Path)
    check_args.add_argument("candidate", type=Path)
    args = parser.parse_args()
    if args.mode == "build":
        build(args.output)
    else:
        print(json.dumps(check(args.source, args.candidate), indent=2, sort_keys=True))


if __name__ == "__main__":
    main()
