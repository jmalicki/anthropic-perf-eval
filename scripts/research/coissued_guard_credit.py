"""Account for both actual executed paths of the pinned coissued guard."""

import argparse
from collections import Counter
import hashlib
import json
from pathlib import Path
import random

import problem
from solver.count_bounds.replay import memory_matches
from upstream.tests import frozen_problem

CAPTURES = {
    "portable": "44c955eca6bc894580834b9df1a7bedc2d1615772e908f86e0a3bb052f6ffb23",
    "7": "af0da595a4b68ca927344cdcda5c48e2e4ce119609acad4635c04101873e35fc",
    "8": "2ae00840be724a3187522b9c8a0ed6d43795942e399f90f1afd18e75e2a8f209",
    "dual-coissued": "9554c8968f4de5e10342c0c4a6b0f52c1d711035f0306ff8c7c1c8600fb11d13",
}
ENGINES = ("alu", "valu", "load", "store", "flow")


def load(folder, name):
    raw = (folder / f"{name}.kernel.json").read_bytes()
    if hashlib.sha256(raw).hexdigest() != CAPTURES[name]:
        raise ValueError(f"wrong pinned capture for {name}")
    return json.loads(raw)


def slots(bundles):
    return Counter((engine, op[0]) for bundle in bundles for engine in ENGINES for op in bundle.get(engine, ()))


def resources(counts):
    by_engine = Counter()
    for (engine, _), count in counts.items():
        by_engine[engine] += count
    return dict(
        arith=by_engine["alu"] + 8 * by_engine["valu"],
        load=by_engine["load"],
        store=by_engine["store"],
        flow=by_engine["flow"],
    )


def execute(kernel, model, seed):
    rng_state = random.getstate()
    try:
        random.seed(seed)
        forest = model.Tree.generate(kernel["forest_height"])
        inputs = model.Input.generate(forest, kernel["batch_size"], kernel["rounds"])
    finally:
        random.setstate(rng_state)
    mem = model.build_mem_image(forest, inputs)
    expected = list(model.reference_kernel2(mem.copy()))[-1]
    machine = model.Machine(mem, kernel["instrs"], model.DebugInfo({}), n_cores=model.N_CORES)
    machine.enable_pause = machine.enable_debug = False
    executed = []
    step = machine.step

    def trace(bundle, core):
        if len(executed) >= len(kernel["instrs"]):
            raise ValueError("execution exceeded the pinned static image length")
        executed.append(bundle)
        return step(bundle, core)

    machine.step = trace
    machine.run()
    if not memory_matches(machine.mem, expected, expected[5], expected[6], True):
        raise ValueError(f"{model.__name__} seed {seed}: values or frame differed")
    return machine.cycle, slots(executed)


def receipt(folder, horizon):
    native = resources(slots(load(folder, "portable")["instrs"]))
    guarded = load(folder, "dual-coissued")
    out = {}
    for header, model in (("7", frozen_problem), ("8", problem)):
        fixed = slots(load(folder, header)["instrs"])
        points = [execute(guarded, model, seed) for seed in (123, 9241)]
        if points[0] != points[1]:
            raise ValueError("ABI paths differ across the two sampled inputs")
        cycles, actual = points[0]
        guard = Counter({("alu", "<"): 1, ("alu", "|"): 1, ("alu", "&"): 1, ("alu", "+"): 1, ("flow", "cond_jump"): 1})
        if header == "8":
            guard["flow", "jump"] += 1
        replaced = Counter({("flow", "add_imm"): 1})
        if actual + replaced != fixed + guard:
            raise ValueError(f"executed path {header} changed work beyond its guard")
        measured = resources(actual)
        out[header] = dict(
            cycles=cycles,
            fixed=resources(fixed),
            added_guard=resources(guard),
            replaced_by_guard=resources(replaced),
            executed=measured,
            remaining_arith=max(0, measured["arith"] - 60 * horizon),
        )
    return dict(horizon=horizon, seeds=[123, 9241], baseline=native, paths=out)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("captures", type=Path)
    parser.add_argument("--horizon", type=int, default=860)
    args = parser.parse_args()
    print(json.dumps(receipt(args.captures, args.horizon), indent=2))


if __name__ == "__main__":
    main()
