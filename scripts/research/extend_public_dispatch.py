"""Build and check an optional third-key code body in the public 861 tape."""

import argparse
import json
import random
from pathlib import Path

from scripts.inspect_schedule import slot_effects
from solver.finite_jump_domains import (
    MASK,
    frozen_header,
    memory_after,
    singleton,
    transfer,
    verify,
)


def masked(op, args):
    """Finite outputs when an arbitrary word meets a nearly all-zero/all-one mask."""
    known = next((v for v in args if v is not None), None)
    if known is None or None not in args or op not in ("&", "|"):
        return None
    masks = [k if op == "&" else k ^ MASK for k in known]
    if any(k.bit_count() > 5 for k in masks):
        return None
    result = set()
    for mask in masks:
        part = mask
        while True:
            result.add(part if op == "&" else part ^ MASK)
            if not part:
                break
            part = (part - 1) & mask
    return frozenset(result) if len(result) <= 128 else None


def prefix_values(kernel, stop, lookup_register):
    # Keep finite address facts and equality tokens. A fresh opaque read cannot
    # certify an equality. Canonical pure expressions can certify equality.
    values = [singleton(0)] * 1536
    known_memory = {i: singleton(v) for i, v in enumerate(frozen_header(kernel))}
    ids = {}

    def intern(expression):
        return ids.setdefault(expression, len(ids) + 1)

    tokens = [intern(("constant", 0))] * 1536
    memory = {i: intern(("constant", v)) for i, v in enumerate(frozen_header(kernel))}
    for tick, b in enumerate(kernel["instrs"][: stop + 1]):
        updates, facts, next_memory = {}, {}, memory.copy()
        if tick == stop:
            lookup = values[lookup_register]
            lookup_memory = memory.copy()
        for engine, slots in b.items():
            for index, slot in enumerate(slots):
                op = slot[0]
                if engine == "store":
                    locations = values[slot[1]]
                    if locations is None:
                        next_memory.clear()
                    else:
                        for address in locations:
                            for i in range(8 if op == "vstore" else 1):
                                word = tokens[slot[2] + i]
                                if (
                                    len(locations) == 1
                                    or next_memory.get(address + i) == word
                                ):
                                    next_memory[address + i] = word
                                else:
                                    next_memory.pop(address + i, None)
                    continue
                output = transfer(engine, slot, values, known_memory)
                for address, value in output.items():
                    i = address - slot[1]
                    if value is None and engine in ("alu", "valu") and op in ("&", "|"):
                        value = masked(op, [values[src + i] for src in slot[2:]])
                    facts[address] = value
                    if value is not None and len(value) == 1:
                        token = intern(("constant", next(iter(value))))
                    elif engine == "load":
                        offset = slot[3] if op == "load_offset" else 0
                        possible = values[slot[2] + offset]
                        delta = i - offset
                        words = (
                            {memory.get(a + delta) for a in possible}
                            if possible is not None
                            else {None}
                        )
                        token = (
                            next(iter(words))
                            if len(words) == 1 and None not in words
                            else intern(("read", tick, index, i))
                        )
                    elif op == "vbroadcast":
                        token = tokens[slot[2]]
                    elif op in ("select", "vselect"):
                        pred, yes, no = (tokens[src + i] for src in slot[2:])
                        token = yes if yes == no else intern(("select", pred, yes, no))
                    elif op == "add_imm":
                        token = intern((op, tokens[slot[2]], slot[3]))
                    else:
                        args = [tokens[src + i] for src in slot[2:]]
                        if op in ("+", "^", "*", "==", "|", "&"):
                            args.sort()
                        token = intern((op, *args))
                    updates[address] = token
        known_memory = memory_after(b, values, known_memory)
        memory = next_memory
        for address, v in facts.items():
            values[address] = v
        for address, v in updates.items():
            tokens[address] = v
    return lookup, values, tokens, lookup_memory


def live_fields(code, layers, dest, width):
    # Once overwritten on every alternative before a read, the old word is dead.
    pending = set(range(dest, dest + width))
    live = set()
    for pcs in layers:
        written = pending.copy()
        for pc in pcs:
            local = set()
            for engine, slots in code[pc].items():
                for slot in slots:
                    w, r = slot_effects(engine, slot)
                    if slot[0] == "jump_indirect":
                        r = [(slot[1], 1)]
                    live.update(q for q in pending if any(a <= q < a + n for a, n in r))
                    local.update(
                        q for q in pending if any(a <= q < a + n for a, n in w)
                    )
            written &= local
        pending -= written
        if not pending:
            break
    return sorted(a - dest for a in live)


def layout_options(old, third, known, program_length, cap, bundle_count, borrowed):
    """Encode optional target scales, with collision and code-extent constraints."""
    from ortools.sat.python import cp_model

    candidates = []
    # Positive scales large enough to clear the original tape. All case offsets
    # must stay distinct even with the full three-bundle recovery body.
    low = max(1, (program_length + 2 - min(old) + min(third) - 1) // min(third))
    high = (cap - 1 - max(old) - bundle_count + 1) // max(third)
    available = {
        next(iter(v)): a
        for a, v in enumerate(known[:-7])
        if v is not None and len(v) == 1 and a not in borrowed
    }
    for scale in range(low, high + 1):
        addrs = {
            pc + scale * key + i
            for pc in old
            for key in third
            for i in range(bundle_count)
        }
        if (
            len(addrs) == len(old) * len(third) * bundle_count
            and min(addrs) >= program_length + 2
        ):
            candidates.append((scale, available.get(scale), max(addrs) + 1))
    if not candidates:
        raise ValueError("no feasible expansion under code-extent cap")
    model = cp_model.CpModel()
    keep = model.new_bool_var("original")
    opts = [model.new_bool_var(f"scale-{v[0]}") for v in candidates]
    model.add_exactly_one([keep, *opts])
    # At the fixed boundaries each emitted helper costs three extra measured
    # issue packets. Baseline is always an option. A second solve emits the
    # least-load expanded witness, breaking ties by code extent.
    model.minimize(3 * sum(opts))
    solver = cp_model.CpSolver()
    solver.parameters.num_workers = 1
    assert solver.solve(model) == cp_model.OPTIMAL and solver.value(keep)
    model.add(keep == 0)
    model.minimize(
        sum(
            (size + (cap + 1) * (reg is None)) * on
            for (_, reg, size), on in zip(candidates, opts)
        )
    )
    assert solver.solve(model) == cp_model.OPTIMAL
    return next(v for v, on in zip(candidates, opts) if solver.value(on)), len(
        candidates
    )


def expand(kernel, certificate, cap):
    p = kernel["instrs"]
    domain = verify(p, certificate, header=frozen_header(kernel))
    assert (
        domain["instruction_sha256"]
        == "e25422b9281428cbde21b50e12606a9d672e9c34ecf706ed186b18c98572b4d4"
    )
    events = domain["indirect"]
    stage = events[0]["step"]
    old = events[0]["targets"]
    original = p[stage]
    [_, dest, addr] = original["load"][0]
    [(_, base)] = original["flow"]
    assert (stage, dest, addr, base) == (772, 1163, 494, 800)
    writes = {
        q
        for e, slots in original.items()
        for slot in slots
        for a, n in slot_effects(e, slot)[0]
        for q in range(a, a + n)
    }
    assert addr not in writes and base not in writes
    layers = [sorted(pc + off for pc in e["targets"]) for e in events for off in (0, 1)]
    layers.extend([pc] for pc in range(61848, len(p)))
    fields = live_fields(p, layers, dest, 8)
    assert fields == [0, 1, 2]
    third, values, tokens, memory = prefix_values(kernel, stage, addr)
    assert third == values[addr] and len(third) == 8 and values[base] == frozenset(old)
    sources = {}
    for key in third:
        wanted = [memory.get(key + i) for i in fields]
        assert None not in wanted
        # Exclude every word in the borrowed VLOAD destination. Those words
        # differ after its replacement by optional setup and the target FMA.
        positions = {
            i: next(
                a
                for a, word in enumerate(tokens)
                if word == v and not dest <= a < dest + 8
            )
            for i, v in zip(fields, wanted)
        }
        sources[key] = positions
    (scale, reg, size), count = layout_options(
        old, third, values, len(p), cap, 3, set(range(dest, dest + 8))
    )
    q = list(p)
    q[stage] = {**original, "load": original["load"][1:], "flow": [["jump", len(p)]]}
    if reg is None:
        q[stage]["load"] = [*q[stage]["load"], ["const", dest, scale]]
        reg = dest
    assert not p[-1].get("flow")
    q[-1] = {**p[-1], "flow": [["halt"]]}
    q.extend(
        [
            {"valu": [["multiply_add", dest, addr, reg, base]]},
            {"flow": [["jump_indirect", dest]]},
        ]
    )
    q.extend([{}] * (size - len(q)))
    for pc in old:
        assert all(
            s[0] in ("select", "vselect", "add_imm") for s in p[pc].get("flow", [])
        )
        assert p[pc + 1].get("flow") == [["jump_indirect", 802]]
        for key, locations in sources.items():
            at = pc + scale * key
            q[at] = {"alu": [["&", dest + i, a, a] for i, a in locations.items()]}
            ops = list(p[pc]["alu"])
            assert ops[7] == ["^", 494, 370, dest + 2]
            ops[7] = ["^", 494, 370, locations[2]]
            q[at + 1] = {**p[pc], "alu": ops}
            q[at + 2] = p[pc + 1]
    info = {
        "baseline": 861,
        "selected_optional_form": "baseline",
        "expanded_case_count": len(old) * len(third),
        "required_fields": fields,
        "target_scale": scale,
        "selector_register": reg,
        "feasible_scales": count,
        "expanded_code_extent": len(q),
        "extra_issue_cycles": 3,
        "net_arithmetic_lanes": 8 + len(fields),
        "net_load_slots": -1 + int(reg == dest),
    }
    return {**kernel, "instrs": q}, info


def compare_full_memory(original, candidate, seeds):
    from upstream.tests import frozen_problem as machine

    for seed in range(seeds):
        random.seed(seed)
        forest = machine.Tree.generate(10)
        inp = machine.Input.generate(forest, 256, 16)
        image = machine.build_mem_image(forest, inp)
        executions = []
        for program in (original, candidate):
            cpu = machine.Machine(image, program["instrs"], machine.DebugInfo({}))
            cpu.enable_pause = False
            cpu.run()
            executions.append(cpu)
        first, second = executions
        assert first.mem == second.mem and (first.cycle, second.cycle) == (861, 864)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("kernel", type=Path)
    parser.add_argument(
        "--certificate",
        type=Path,
        default=Path("docs/studies/public-861-target-certificate.json"),
    )
    parser.add_argument("--out", type=Path)
    parser.add_argument("--code-cap", type=int, default=750000)
    parser.add_argument("--compare-memory-seeds", type=int, default=0)
    args = parser.parse_args()
    kernel = json.loads(args.kernel.read_text())
    candidate, info = expand(
        kernel,
        json.loads(args.certificate.read_text()),
        args.code_cap,
    )
    if args.out:
        args.out.write_text(json.dumps(candidate, separators=(",", ":")))
    compare_full_memory(kernel, candidate, args.compare_memory_seeds)
    info["full_memory_seeds"] = args.compare_memory_seeds
    print(json.dumps(info, indent=2))
