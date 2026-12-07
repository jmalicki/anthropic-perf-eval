"""Price selected producer, bank and immediate-encoding options across the actual engine ports."""

import argparse
from collections import Counter, defaultdict
import gzip
from hashlib import sha256
from itertools import groupby
import json
from pathlib import Path
import random

from ortools.sat.python import cp_model

import problem
from anchor_relaxation import scaled_bit
from scripts.research.scratch_order_cut import decode
from semantic_floor import BINARY, MASK, lift
from upstream.tests import frozen_problem

GUARDED = "049acc81cec4303be002d2aebaedcbf0412d231e4187d839287361e319a4880c"


def replay(program, model):
    class Trace(model.Machine):
        def step(self, instr, core):
            self.path.append(instr)
            super().step(instr, core)

    random.seed(123)
    tree = model.Tree.generate(10)
    inputs = model.Input.generate(tree, 256, 16)
    memory = model.build_mem_image(tree, inputs)
    machine = Trace(memory, program, model.DebugInfo({}), n_cores=1)
    machine.path = []
    machine.run()
    reference = list(model.reference_kernel2(memory.copy()))[-1]
    a, b = memory[5:7]
    if machine.mem[:a] != reference[:a] or machine.mem[b:] != reference[b:] or machine.cycle != 894:
        raise ValueError("guarded program failed full-machine replay")
    return machine.path


def binary_recipe(value, known):
    # Source word operands may be reused. The result changes engine, not value.
    return any((value - x) & MASK in known or (x - value) & MASK in known or x ^ value in known for x in known)


def audit(path):
    count = Counter({e: sum(len(b.get(e, ())) for b in path) for e in ("load", "alu", "valu", "flow", "store")})
    straight = [{e: [s for s in slots if s[0] not in ("jump", "cond_jump")] for e, slots in b.items()} for b in path]
    packs = []
    terms, _, _ = lift(straight, vector_fmas=packs)
    fmas = iter(packs)
    ops = decode(straight, split_binary=False)
    words = {}
    known_words = {}
    readers = defaultdict(set)
    read_lanes = defaultdict(set)
    splats = {}
    coefficient_uses = defaultdict(set)
    literal_sites = set()
    ready_literals = set()
    for _, block in groupby(ops, key=lambda o: o.cycle):
        writes = {}
        values = {}
        for issue in block:
            for word in issue.reads:
                if word in words:
                    producer, lane = words[word]
                    readers[producer].add(issue.index)
                    read_lanes[producer].add(lane)
            name = issue.slot[0]
            if name == "vbroadcast":
                splats[issue.index] = words[issue.slot[2]][0]
            if name == "multiply_add":
                group = next(fmas)
                if any(all(scaled_bit(terms, n, scale) for n in group) for scale in (-4, -8)):
                    for operand in issue.slot[2:4]:
                        if operand in words and words[operand][0] in splats:
                            coefficient_uses[words[operand][0]].add(issue.index)
            if name == "const":
                literal_sites.add(issue.index)
                known = {v for v in known_words.values() if v is not None}
                if len(known_words) < problem.SCRATCH_SIZE:
                    known.add(0)
                if binary_recipe(issue.slot[2] & MASK, known):
                    ready_literals.add(issue.index)
            for lane, word in enumerate(issue.writes):
                writes[word] = (issue.index, lane)
                vector = issue.engine == "valu" or name == "vselect"

                def get(base):
                    return known_words.get(base + (lane if vector and name != "vbroadcast" else 0), 0)

                args = issue.slot[2:]
                v = None
                if name == "const":
                    v = args[0] & MASK
                elif name == "vbroadcast":
                    v = get(args[0])
                elif name == "add_imm" and get(args[0]) is not None:
                    v = (get(args[0]) + args[1]) & MASK
                elif name in BINARY or name == "multiply_add":
                    operands = [get(p) for p in args]
                    if all(x is not None for x in operands):
                        if name == "multiply_add":
                            v = (operands[0] * operands[1] + operands[2]) & MASK
                        elif name not in ("//", "cdiv", "%") or operands[1] != 0:
                            v = BINARY[name](*operands) & MASK
                elif name in ("vselect", "select"):
                    test, yes, no = map(get, args)
                    if test is not None:
                        v = yes if test else no
                    elif yes == no:
                        v = yes
                values[word] = v
        words.update(writes)
        known_words.update(values)
    exclusive = {}
    for splat, uses in coefficient_uses.items():
        lit = splats[splat]
        if readers[splat] != uses or lit not in literal_sites or readers[lit] != {splat}:
            raise ValueError("shared coefficient owner")
        exclusive[len(uses)] = lit
    if set(exclusive) != {16, 32}:
        raise ValueError("coefficient guard mismatch")
    forward = {
        p
        for p in splats
        if all(ops[i].engine == "alu" or (ops[i].engine == "valu" and ops[i].slot[0] in BINARY) for i in readers[p])
    }
    narrow = {p for p in splats if len(read_lanes[p]) == 1}
    if forward & narrow or coefficient_uses.keys() & (forward | narrow):
        raise ValueError("overlapping materialization classes")
    return {
        "engine": dict(count),
        "arithmetic": count["alu"] + 8 * count["valu"],
        "literal_loads": len(literal_sites),
        "all_broadcasts": len(splats),
        "binary_forwardable": len(forward),
        "one_lane": len(narrow),
        "ready_literal_candidates": len(ready_literals),
        "retired_literal_is_ready": {str(n): p in ready_literals for n, p in exclusive.items()},
    }


def capacity(facts, aim, *, banks, forward, narrow, literal_policy, pointer_mode, midpoint_cost):
    m = cp_model.CpModel()
    counts = facts["engine"]

    def number(maximum, name):
        return m.new_int_var(0, maximum, name)

    hs, hj, ds, dj = [number(16, n) for n in ("high_separate", "high_shared", "dual_separate", "dual_shared")]
    high, dual = hs + hj, ds + dj
    m.add(high <= 16)
    m.add(dual <= 16)
    m.add(high + dual <= 32)
    if pointer_mode == "original":
        m.add(high + dual == 0)
    elif pointer_mode == "forced":
        m.add(high + dual == 32)
    elif pointer_mode != "open":
        raise ValueError(pointer_mode)

    def at_least(expression, limit, name):
        yes = m.new_bool_var(name)
        m.add(expression >= limit).only_enforce_if(yes)
        m.add(expression < limit).only_enforce_if(~yes)
        return yes

    setup = at_least(high + dual, 1, "build_palette")
    high_dead = at_least(high, 16, "delete_high_splat")
    low_dead = at_least(high + dual, 32, "delete_low_splat")
    retired = high_dead + low_dead
    bank = number(facts["all_broadcasts"] if banks else 0, "banked")
    forwarded = number(facts["binary_forwardable"] if forward else 0, "forwarded")
    single = number(facts["one_lane"] if narrow else 0, "single_word")
    m.add(bank + forwarded + single <= facts["all_broadcasts"] - retired)
    lit_alu = number(facts["literal_loads"], "alu_literal")
    lit_flow = number(facts["literal_loads"], "flow_literal")
    m.add(lit_alu + lit_flow <= facts["literal_loads"] - retired)
    if literal_policy == "keep":
        m.add(lit_flow + lit_alu == 0)
    elif literal_policy == "source":
        m.add(
            lit_alu
            <= facts["ready_literal_candidates"]
            - int(facts["retired_literal_is_ready"]["16"]) * high_dead
            - int(facts["retired_literal_is_ready"]["32"]) * low_dead
        )
    elif literal_policy != "unrestricted":
        raise ValueError(literal_policy)
    mid_flow = number(midpoint_cost, "midpoints_on_flow")
    m.add(mid_flow <= midpoint_cost * setup)
    # Grant all one-lane broadcasts free by moving their producer to the demanded
    # register. The schedule and storage assignment must establish this in practice.
    ar = (
        facts["arithmetic"]
        - 16 * high
        - 8 * dual
        - 8 * (retired + bank + forwarded + single)
        + lit_alu
        + midpoint_cost * setup
        - mid_flow
    )
    load = counts["load"] + hj - ds + bank - retired - lit_alu - lit_flow
    flow = counts["flow"] + 3 * hs + hj + 2 * ds + mid_flow + lit_flow
    store = counts["store"] + 24 * hs + 40 * hj + 16 * ds + 32 * dj + 8 * bank
    for work, cap in ((load, 2), (flow, 1), (store, 2)):
        m.add(work <= aim * cap)
    m.minimize(ar)
    solver = cp_model.CpSolver()
    solver.parameters.num_workers = 1
    solver.parameters.random_seed = 0
    solver.parameters.max_deterministic_time = 1
    status = solver.solve(m)
    answer = {"status": solver.status_name(status), "deterministic_time": solver.response_proto.deterministic_time}
    if status == cp_model.INFEASIBLE:
        return answer
    if status != cp_model.OPTIMAL:
        raise ValueError("count optimum unresolved")
    all_values = {
        "arithmetic": ar,
        "excess": ar - 60 * aim,
        "flow": flow,
        "load": load,
        "store": store,
        "missing_high_separate": hs,
        "missing_high_shared": hj,
        "dual_separate": ds,
        "dual_shared": dj,
        "forwarded": forwarded,
        "narrowed": single,
        "banked": bank,
        "scalar_literal": lit_alu,
        "flow_literal": lit_flow,
        "midpoint_flow": mid_flow,
    }
    return answer | {k: solver.value(v) for k, v in all_values.items()}


def run(tape):
    prog = json.loads(gzip.decompress(tape.read_bytes()))
    if sha256(json.dumps(prog, sort_keys=True, separators=(",", ":")).encode()).hexdigest() != GUARDED:
        raise ValueError("unexpected guarded program")
    result = {}
    for header, model in ((7, frozen_problem), (8, problem)):
        facts = audit(replay(prog, model))
        cases = {}
        for label, bank, fw, nw, lits, pointer, mid in (
            ("original", False, False, False, "keep", "original", 64),
            ("forced_palette", False, False, False, "keep", "forced", 64),
            ("open_palette", False, False, False, "keep", "open", 64),
            ("open_and_banks", True, False, False, "unrestricted", "open", 64),
            ("open_with_all_literal_alternatives", True, True, True, "unrestricted", "open", 64),
            ("open_with_source_literal_alternatives", True, True, True, "source", "open", 64),
            ("source_literal_zero_setup_control", True, True, True, "source", "open", 0),
        ):
            cases[label] = capacity(
                facts,
                860,
                banks=bank,
                forward=fw,
                narrow=nw,
                literal_policy=lits,
                pointer_mode=pointer,
                midpoint_cost=mid,
            )
        result[str(header)] = {"observed": facts, "price": cases}
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("guarded", type=Path)
    print(json.dumps(run(parser.parse_args().guarded), indent=2, sort_keys=True))
