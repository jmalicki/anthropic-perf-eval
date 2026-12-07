"""Price Cartesian fusion of independent gain and bias selectors on a physical classifier."""

from __future__ import annotations

import json
import ortools
from random import Random

from problem import DebugInfo, Machine
from upstream.problem import DebugInfo as FrozenDebugInfo, Machine as FrozenMachine

from scripts.research import dispatch_rungs as rung
from scripts.research.dispatch_independent import checked_graph, fingerprint
from scripts.research.dispatch_promotion import access
from scripts.research.dispatch_replay import materialize
from scripts.research.dispatch_schedule import solve_case
from solver.control_dispatch.fusion import fuse_register_cases

BASE = 32
GAINS = (3, 5, 11, 17)
BIASES = (2, 7, 13, 19)
U32 = 2**32 - 1
BACKGROUND = (0, 0, 0, 0)


def programs(profile):
    # Source inputs are x, gain selector, bias input, affine offset in words 1..4.
    constants = {10: BASE, 11: BASE + len(GAINS), 12: len(BIASES), 13: 3, 14: 5, 15: 7}
    constants.update({20 + i: v for i, v in enumerate(GAINS)})
    constants.update({24 + i: v for i, v in enumerate(BIASES)})
    if profile == "normalized_input":
        prep = [("*", 40, 1, 14), ("+", 41, 40, 15), ("^", 42, 41, 4), ("+", 43, 42, 1)]
        x, bias_key = 43, 3
    elif profile == "encoded_bias":
        prep = [("^", 40, 3, 4), (">>", 41, 40, 14), ("&", 42, 41, 13)]
        x, bias_key = 1, 42
    else:
        raise ValueError(profile)
    left = [{"alu": [("*", 60, x, 20 + i)], "flow": [("jump_indirect", 51)]} for i in range(len(GAINS))]
    original_exit = BASE + len(GAINS) + len(BIASES)
    right = [{"alu": [("+", 61, 4, 24 + i)], "flow": [("jump", original_exit)]} for i in range(len(BIASES))]
    routes = {}
    for name in ("original", "fused"):
        if name == "original":
            keys = [("+", 50, 2, 10), ("+", 51, bias_key, 11)]
            tables = [left, right]
        else:
            keys = [("*", 48, 2, 12), ("+", 49, bias_key, 10), ("+", 50, 48, 49)]
            join = BASE + len(left) * len(right)
            tables = [
                fuse_register_cases(left, right, next_jump=("jump", join), scratch_access=access, capacity=rung.CAPS)
            ]
        code = [{"alu": [op]} for op in prep + keys]
        entry = len(code)
        code.append({"flow": [("jump_indirect", 50)]})
        stages = [[i] for i in range(len(code))]
        code.extend({} for _ in range(BASE - len(code)))
        links = {}
        previous = [entry]
        for table in tables:
            targets = list(range(len(code), len(code) + len(table)))
            links.update({pc: targets for pc in previous})
            code.extend(table)
            stages.append(targets)
            previous = targets
        finish = len(code)
        code.extend([{}, {"alu": [("+", 62, 60, 61)]}])
        stages.extend([[finish], [finish + 1]])
        routes[name] = rung.Program(name, code, {}, constants, stages, links)
    return routes


def verify(profile, impl, schedule, finish):
    fixed, families = schedule
    checked_graph(impl, BACKGROUND, (fixed, list(families.items())))
    linked = materialize(impl, fixed, families, finish)
    for g in range(len(GAINS)):
        for b in range(len(BIASES)):
            for seed in (17, 611):
                random = Random(seed * 100 + g * 4 + b)
                scratch = [random.getrandbits(32) for _ in range(rung.SCRATCH)]
                memory = [random.getrandbits(32) for _ in range(64)]
                scratch[2] = g
                for word, value in impl.constants.items():
                    scratch[word] = value
                x, offset = scratch[1], scratch[4]
                if profile == "normalized_input":
                    scratch[3] = b
                    x = ((((x * 5 + 7) & U32) ^ offset) + x) & U32
                else:
                    scratch[3] = ((scratch[3] & ~(3 << 5)) | (b << 5)) ^ offset
                gain_value = (x * GAINS[g]) & U32
                bias_value = (offset + BIASES[b]) & U32
                for machine_type, debug_info in ((Machine, DebugInfo), (FrozenMachine, FrozenDebugInfo)):
                    machine = machine_type(list(memory), linked.code, debug_info({}), n_cores=1)
                    machine.enable_debug = machine.enable_pause = False
                    machine.cores[0].scratch[:] = scratch
                    machine.run()
                    if (
                        machine.cores[0].scratch[60:63] != [gain_value, bias_value, (gain_value + bias_value) & U32]
                        or machine.mem != memory
                        or machine.cycle != finish
                    ):
                        raise ValueError("physical classifier disagrees with its scalar reference")
    return 64


def run():
    rows = []
    for profile in ("normalized_input", "encoded_bias"):
        routes = programs(profile)
        for arm in ("original", "fused", "open"):
            result, calendar = solve_case(
                routes if arm == "open" else {arm: routes[arm]}, BACKGROUND, budget=1, pricing=True
            )
            impl = routes[result["implementation"]]
            executions = verify(profile, impl, calendar, result["cycles"])
            fixed, families = calendar
            rows.append(
                dict(
                    profile=profile,
                    arm=arm,
                    source_sha256=fingerprint(impl),
                    executions=executions,
                    common=fixed,
                    families=sorted(families.items()),
                    **result,
                )
            )
    return {"ortools": ortools.__version__, "deterministic_budget": 1, "workers": 1, "seed": 0, "runs": rows}


if __name__ == "__main__":
    print(json.dumps(run(), indent=2))
