"""Select two one-FMA packet-address hops for a dense three-level tile."""

import argparse
import json
from dataclasses import asdict, dataclass
from itertools import product

VLEN = 8
TRIPLE = 3
RECORDS = 1 + 4 + 16
PITCH = TRIPLE * RECORDS
WORD_MASK = (1 << 32) - 1


@dataclass(frozen=True)
class Hop:
    steps: tuple[int, int]
    polarity: bool

    def offset(self, high, low):
        factor = 2 * low - 1 if self.polarity else low - 2
        return self.steps[high] * factor


@dataclass(frozen=True)
class Tile:
    center: int
    hops: tuple[Hop, Hop]

    def levels(self):
        positions = [self.center]
        yield positions
        for hop in self.hops:
            positions = [p + hop.offset(h, b) for p in positions for h, b in product(range(2), repeat=2)]
            yield positions


def select_tile(budget, *, allow_polarity=True):
    """Minimize extra sign selects within two signed, common-stride-pair hops."""
    from ortools.sat.python import cp_model

    model = cp_model.CpModel()
    center = model.new_int_var(0, RECORDS - 1, "root_record")
    parents, records, stages = [center], [center], []
    for stage in range(2):
        choose_sign = model.new_bool_var(f"polarity_{stage}")
        if not allow_polarity:
            model.add(choose_sign == 0)
        steps = tuple(model.new_int_var(1 - RECORDS, RECORDS - 1, f"s{stage}_{i}") for i in range(2))
        # Exchanging the two high-bit arms changes only subtree placement.
        model.add(steps[0] < steps[1])
        offsets = []
        for h, b in product(range(2), repeat=2):
            offset = model.new_int_var(1 - RECORDS, RECORDS - 1, f"d{stage}_{h}{b}")
            model.add(offset == steps[h] * (b - 2)).only_enforce_if(~choose_sign)
            model.add(offset == steps[h] * (2 * b - 1)).only_enforce_if(choose_sign)
            offsets.append(offset)
        children = []
        for parent in parents:
            for offset in offsets:
                child = model.new_int_var(0, RECORDS - 1, f"p{len(records) + len(children)}")
                model.add(child == parent + offset)
                children.append(child)
        records.extend(children)
        parents = children
        stages.append((choose_sign, steps))
    model.add_all_different(records)
    # Every coordinate occurs once, so the tile has a known first moment.
    model.add(sum(records) == RECORDS * (RECORDS - 1) // 2)
    model.minimize(sum(sign for sign, _ in stages))
    solver = cp_model.CpSolver()
    solver.parameters.max_deterministic_time = budget
    solver.parameters.num_search_workers = 1
    status = solver.solve(model)
    report = dict(status=solver.status_name(status), deterministic_time=solver.response_proto.deterministic_time)
    if status not in (cp_model.OPTIMAL, cp_model.FEASIBLE):
        return None, report
    hops = []
    for sign, (first, second) in stages:
        coefficients = (TRIPLE * solver.value(first), TRIPLE * solver.value(second))
        hops.append(Hop(coefficients, solver.boolean_value(sign)))
    tile = Tile(TRIPLE * solver.value(center), (hops[0], hops[1]))
    report["extra_sign_selects_per_group"] = sum(h.polarity for h in tile.hops)
    if sorted(p for row in tile.levels() for p in row) != list(range(0, PITCH, TRIPLE)):
        raise AssertionError("solver tile failed independent coverage check")
    return tile, report


def verify_machine(tile, machine_module, *, pitch=PITCH, root_first=False):
    """Issue both actual address FMAs and use their results for each path's VLOADs."""
    model = machine_module
    tree = model.Tree(10, list(range(2047)))
    memory = model.build_mem_image(tree, model.Input([0] * 256, [0] * 256, 16))
    before = memory.copy()
    base = memory[5]  # All pointers move together with the ABI.
    window_offset = -5 if root_first else 0
    ports = (6, 7, 5) if root_first else (0, 1, 2)
    program, checks, windows = [], {}, []
    levels = list(tile.levels())
    payload = set()
    for g in range(8):
        for d, starts in enumerate(levels):
            depth = 3 + 2 * d
            for j, start in enumerate(starts):
                # The hash predicates are mirrored: one chooses the left child.
                ordinal = g * len(starts) + len(starts) - 1 - j
                root = (1 << depth) - 1 + ordinal
                p = base + pitch * g + start + window_offset
                windows.append(p)
                for offset, node in zip(ports, (2 * root + 1, 2 * root + 2, root), strict=True):
                    if p + offset in payload:
                        raise ValueError("colliding payload fields")
                    payload.add(p + offset)
                    program.extend(
                        (
                            {"load": [("const", 0, memory[4] + node), ("const", 1, p + offset)]},
                            {"load": [("load", 2, 0)]},
                            {"store": [("store", 1, 2)]},
                        )
                    )
    constants = sorted({-2, -1, 1, *(s for h in tile.hops for s in h.steps)})
    regs = {}
    for i, value in enumerate(constants):
        regs[value] = 128 + VLEN * i
        program.append({"load": [("const", 0, value & WORD_MASK)]})
        program.append({"valu": [("vbroadcast", regs[value], 0)]})
    # Each batch walks eight independent paths in parallel. The terminal ordinal
    # fixes the expected heap values independently of the proposed address steps.
    for first in range(0, 128, VLEN):
        paths = list(range(first, first + VLEN))

        def inputs(dest, values):
            for i in range(0, VLEN, 2):
                program.append({"load": [("const", dest + j, values[j] & WORD_MASK) for j in (i, i + 1)]})

        inputs(8, [base + pitch * (n // 16) + tile.center + window_offset for n in paths])
        for level in range(3):
            for i, n in enumerate(paths):
                program.append({"load": [("vload", 80, 8 + i)]})
                root = (1 << (3 + 2 * level)) - 1 + (n >> (4 - 2 * level))
                checks[len(program) - 1] = (2 * root + 1, 2 * root + 2, root)
            if level == 2:
                break
            shift = 2 - 2 * level
            hop = tile.hops[level]
            inputs(16, [1 - ((n >> (shift + 1)) & 1) for n in paths])
            # The low digit comes from a lazy hash word with arbitrary upper bits.
            # Only the already available high branch predicate is granted.
            low_bits = [1 - ((n >> shift) & 1) for n in paths]
            inputs(24, [(n * 1315423910) | b for n, b in zip(paths, low_bits, strict=True)])
            program.append({"flow": [("vselect", 32, 16, regs[hop.steps[1]], regs[hop.steps[0]])]})
            if hop.polarity:
                program.append({"valu": [("&", 48, 24, regs[1])]})
                program.append({"flow": [("vselect", 40, 48, regs[1], regs[-1])]})
            else:
                program.append({"valu": [("|", 40, 24, regs[-2])]})
            program.append({"valu": [("multiply_add", 8, 32, 40, 8)]})

    class Probe(model.Machine):
        def step(self, instr, core):
            super().step(instr, core)
            if (expected := checks.get(core.pc - 1)) is not None and tuple(
                core.scratch[80 + port] for port in ports
            ) != expected:
                raise ValueError("actual VLOAD returned the wrong children or root")

    if len(payload) != 504 or min(payload) < base or max(payload) >= memory[6] + 256:
        raise ValueError("full program footprint exceeds the declared input lease")
    if min(windows) < 0 or max(windows) + VLEN > memory[6] + 256:
        raise ValueError("a VLOAD crosses the benchmark image")
    engine = Probe(memory, program, model.DebugInfo({}))
    engine.run()
    if any(
        memory_word != prior
        for i, (memory_word, prior) in enumerate(zip(engine.mem, before, strict=True))
        if i not in payload
    ):
        raise ValueError("unleased memory changed")
    return dict(
        header_words=memory[4],
        payload_words=len(payload),
        checked_vloads=len(checks),
        pitch=pitch,
        ports=ports,
        read_span=[min(windows), max(windows) + VLEN],
        write_span=[min(payload), max(payload) + 1],
    )


def main():
    import problem
    from upstream.tests import frozen_problem

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--deterministic-time", type=float, default=5.0)
    args = parser.parse_args()
    tile, result = select_tile(args.deterministic_time)
    _, control = select_tile(args.deterministic_time, allow_polarity=False)
    report = dict(control=control, result=result)
    if tile:
        report["tile"] = asdict(tile)
        report["replays"] = [
            verify_machine(tile, m, pitch=pitch, root_first=tail)
            for m in (frozen_problem, problem)
            for pitch, tail in ((63, False), (64, True))
        ]
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
