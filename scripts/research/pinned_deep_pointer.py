"""Specialize physically ready P=i+1 pointer advances on one fixed calendar."""

from collections import defaultdict
from copy import deepcopy
from dataclasses import dataclass

from problem import SCRATCH_SIZE, SLOT_LIMITS, VLEN
from scripts.inspect_schedule import Schedule, slot_effects, slot_ints


@dataclass(frozen=True)
class ParityChoice:
    """A virtual SSA replacement edge. Physical scratch is assigned separately."""

    restored_value: str
    parity_value: str
    parity_op: int
    removed_select: int
    fma_op: int

    def edges(self):
        return ((self.restored_value, self.parity_op), (self.parity_value, self.fma_op))


def assign_parity_bank(old, lane_ticks, fma_tick, reads, writes, end_tick, *, size=SCRATCH_SIZE):
    """Allocate the extended parity lifetime without disturbing other owners."""
    if len(lane_ticks) != VLEN or any(t >= fma_tick for t in lane_ticks):
        raise ValueError("incomplete parity before FMA")

    def next_write(address, after):
        return min((tick for tick in writes.get(address, ()) if tick >= after), default=end_tick)

    if all(next_write(old + lane, t + 1) >= fma_tick for lane, t in enumerate(lane_ticks)):
        return old

    def fits(base):
        for lane, write in enumerate(lane_ticks):
            word = base + lane
            last = next_write(word, write)
            if last == write or last < fma_tick:
                return False
            if any(write < tick <= last for tick in reads.get(word, ())):
                return False
        return True

    return next((base for base in range(size - VLEN + 1) if fits(base)), None)


def specialize(kernel, graph, *, selected=None, virtual_choices=None):
    """Return a candidate for a P=i+1 layout arm and per-site results.

    The caller supplies a validated P=i+1 window (B-k=1) and verifies the
    complete transformed image under that ABI. This probe is for emitted
    native SSA; it leaves the original bundle numbers intact.
    """
    model = Schedule(graph, kernel)
    program = deepcopy(kernel["instrs"])
    observed_writes = defaultdict(list)
    observed_reads = defaultdict(list)
    for tick, bundle in enumerate(program):
        for engine, slots in bundle.items():
            if engine == "debug":
                continue
            for slot in slots:
                writes, reads = slot_effects(engine, slot)
                for effects, observed in ((writes, observed_writes), (reads, observed_reads)):
                    for address, width in effects:
                        for a in range(address, address + width):
                            observed[a].append(tick)

    def value(name):
        return model.values[name]

    def source(op):
        return model.operand_names(op)

    def producer(name):
        return model.ssa[value(name).definer]

    def lowered(op):
        result = []
        for row, _ in model.lowered_of[op["id"]]:
            tick, engine, slot = row["cycle"], row["engine"], slot_ints(row["slot"])
            if program[tick].get(engine, []).count(slot) != 1:
                raise ValueError("cannot bind physical slot")
            result.append((tick, engine, slot))
        return result

    def literal(name):
        op = producer(name)
        if op["opcode"] == "vbroadcast":
            op = producer(source(op)[0])
        if op["opcode"] in ("const_choice", "const"):
            return op["srcs"][0]["Imm"]
        raise ValueError("expected scalar or broadcast literal")

    def alive(address, last, use):
        return last < use and not any(last < t < use for t in observed_writes[address])

    declines, changes = {}, {}
    for fma in model.ssa.values():
        reg = fma.get("region") or {}
        if reg.get("kind") != "index_step" or reg.get("round") not in (8, 9):
            continue
        if fma["opcode"] != "multiply_add":
            continue
        tag = (reg["round"], reg["group"])
        if selected is not None and tag not in selected:
            continue
        try:
            pointer, two, addend = source(fma)
            select = producer(addend)
            bit, bias_m1, bias = source(select)
            parity = producer(bit)
            state, one = source(parity)
            bias_op = producer(bias)
            bias_sub = producer(source(bias_op)[0])
            bias_const, forest = source(bias_sub)
            forest_load = producer(forest)
            if not (
                fma["engine"] == "valu"
                and literal(two) == 2
                and select["opcode"] == "vselect"
                and parity["opcode"] == "&"
                and literal(one) == 1
                and source(producer(bias_m1)) == [bias, one]
                and producer(bias_m1)["opcode"] == "-"
                and bias_op["opcode"] == "vbroadcast"
                and bias_sub["opcode"] == "-"
                and literal(bias_const) == 9
                and forest_load["opcode"] == "load"
                and literal(source(forest_load)[0]) == 4
            ):
                raise ValueError("different recurrence")
            if model.readers.get(bit) != [select["id"]] or model.readers.get(addend) != [fma["id"]]:
                raise ValueError("another use of old parity or addend")
            if any(model.readers.get(lane) for name in (bit, addend) for lane in value(name).lanes):
                raise ValueError("scalar lane use of old parity or addend")
            restores = [
                model.ssa[i]
                for i in model.readers[state]
                if model.ssa[i]["opcode"] == "^"
                and source(model.ssa[i])[0] == state
                and literal(source(model.ssa[i])[1]) == 0xB55A4F09
            ]
            (restore,) = restores
            choice = ParityChoice(restore["dest"], bit, parity["id"], select["id"], fma["id"])
            rticks = {}
            restored = value(choice.restored_value).addr
            for tick, engine, slot in lowered(restore):
                writes, _ = slot_effects(engine, slot)
                for addr, width in writes:
                    rticks.update((a, tick) for a in range(addr, addr + width))
            ((ft, fe, fs),) = lowered(fma)
            ((st, se, ss),) = lowered(select)
            if fs != [
                "multiply_add",
                value(fma["dest"]).addr,
                value(pointer).addr,
                value(two).addr,
                value(addend).addr,
            ] or ss[1:3] != [fs[4], value(bit).addr]:
                raise ValueError("unexpected physical recurrence")
            edits = []
            covered = set()
            source_ticks = {}
            for tick, engine, slot in lowered(parity):
                width = VLEN if engine == "valu" else 1
                offset = slot[1] - value(bit).addr
                if slot != ["&", value(bit).addr + offset, value(state).addr + offset, value(one).addr + offset]:
                    raise ValueError("unexpected parity inputs")
                for n in range(offset, offset + width):
                    a = restored + n
                    if a not in rticks or not alive(a, rticks[a], tick):
                        raise ValueError("restored word unavailable at old parity tick")
                    covered.add(n)
                    source_ticks[n] = tick
                edits.append((tick, engine, slot, [*slot[:2], restored + offset, slot[3]]))
            if covered != set(range(VLEN)):
                raise ValueError("parity does not define all lanes")
            old_base = value(choice.parity_value).addr
            lane_ticks = [source_ticks[lane] for lane in range(VLEN)]
            bit_base = assign_parity_bank(old_base, lane_ticks, ft, observed_reads, observed_writes, len(program))
            if bit_base is None:
                raise ValueError("no physical bank for extended parity lifetime")
            if bit_base != old_base:
                for n, tick in source_ticks.items():
                    old = old_base + n
                    last = min((t for t in observed_writes[old] if t > tick), default=len(program))
                    if any(tick < t <= last and t != st for t in observed_reads[old]):
                        raise ValueError("old parity storage has unrelated physical readers")
                edits = [(t, e, old, [new[0], new[1] - old_base + bit_base, *new[2:]]) for t, e, old, new in edits]
        except (ValueError, TypeError, IndexError, KeyError) as exc:
            declines[tag] = str(exc)
            continue
        edits.append((ft, fe, fs, [*fs[:4], bit_base]))
        for tick, engine, old, new in edits:
            slots = program[tick][engine]
            slots[slots.index(old)] = new
        program[st][se].remove(ss)
        if not program[st][se]:
            del program[st][se]
        for n, tick in source_ticks.items():
            observed_writes[bit_base + n].append(tick)
            observed_reads[bit_base + n].append(ft)
        changes[tag] = st
        if virtual_choices is not None:
            virtual_choices[tag] = choice
    return dict(kernel, instrs=program), changes, declines


def rebase_header7(kernel, graph):
    """Shift the owned deep window to lane 6, preparing the header-7 arm."""
    model = Schedule(graph, kernel)
    program = deepcopy(kernel["instrs"])

    def incoming(op):
        return [model.ssa[model.values[name].definer] for name in model.operand_names(op)]

    def physical(op):
        (row,) = (row for row, _ in model.lowered_of[op["id"]])
        tick, engine, slot = row["cycle"], row["engine"], slot_ints(row["slot"])
        actual = program[tick][engine]
        if actual.count(slot) != 1:
            raise ValueError("cannot bind physical slot")
        return actual[actual.index(slot)], tick

    def owned_literal(op, adjust):
        name = op["dest"]
        if len(model.readers[name]) != 1:
            raise ValueError("initial packet constant has another reader")
        slot, _ = physical(op)
        current = op["srcs"][0]["Imm"]
        if op["opcode"] not in ("const", "const_choice") or slot[0] not in ("const", "add_imm") or slot[-1] != current:
            raise ValueError("live immediate must have private literal lowering")
        slot[-1] += adjust

    regions = defaultdict(list)
    for op in model.ssa.values():
        r = op.get("region") or {}
        if r.get("round") in (8, 9, 10):
            regions[r["round"], r.get("group"), r["kind"]].append(op)

    def of_kind(region, opcode):
        return [op for op in regions[region] if op["opcode"] == opcode]

    # Find the two inner select arms of each initial address bias tree.
    immediates, recurrence = set(), set()
    loads, readsites = [], []
    for g in range(graph["run_options"]["batch_size"] // VLEN):
        (a8,) = of_kind((8, g, "index_step"), "multiply_add")
        (a9,) = of_kind((9, g, "index_step"), "multiply_add")
        init, _, sel8 = incoming(a8)
        address, _ = incoming(init)
        _, _, outer = incoming(address)
        _, *inner = incoming(outer)
        if [op["opcode"] for op in (init, address, outer, *inner)] != [
            "-",
            "multiply_add",
            "vselect",
            "vselect",
            "vselect",
        ]:
            raise ValueError("unrecognized initial packet bias tree")
        for op in inner:
            for broadcast in incoming(op)[1:]:
                (difference,) = incoming(broadcast)
                base_add, _ = incoming(difference)
                forest, const = incoming(base_add)
                if [node["opcode"] for node in (broadcast, difference, base_add, forest)] != [
                    "vbroadcast",
                    "-",
                    "+",
                    "load",
                ]:
                    raise ValueError("unrecognized initial offset arm")
                immediates.add(const["id"])
        for sel in (sel8, incoming(a9)[2]):
            _, _, bias = incoming(sel)
            (bias_calc,) = incoming(bias)
            bias_literal, _ = incoming(bias_calc)
            recurrence.add((bias_literal["id"], bias_calc["id"]))

        for round_, pointer in ((8, init), (9, a8), (10, a9)):
            group_loads = of_kind((round_, g, "tree_access:gather"), "vload")
            if len(group_loads) != VLEN:
                raise ValueError("pointer must supply one load per lane")
            addr_group = model.values[pointer["dest"]]
            if set(model.operand_names(op)[0] for op in group_loads) != set(addr_group.lanes):
                raise ValueError("unexpected pointer owners")
            expected = {a8["id"] if round_ == 8 else a9["id"]} if round_ < 10 else set()
            if set(model.readers.get(addr_group.name, ())) != expected:
                raise ValueError("extra reader of changed pointer")
            for lane in addr_group.lanes:
                if len(model.readers.get(lane, ())) != 1:
                    raise ValueError("extra reader of changed pointer lane")
            for op in group_loads:
                pkt = model.values[op["dest"]]
                if model.readers.get(pkt.name) or any(model.readers.get(lane) for lane in pkt.lanes[:7]):
                    raise ValueError("unmodeled window use")
                (reader_id,) = model.readers[pkt.lanes[7]]
                reader = model.ssa[reader_id]
                read, consumer_tick = physical(reader)
                load, load_tick = physical(op)
                if read[0] != "^" or read[2:].count(pkt.addr + 7) != 1 or load[:2] != ["vload", pkt.addr]:
                    raise ValueError("unexpected physical window consumer")
                if load_tick >= consumer_tick:
                    raise ValueError("non-temporal load read")
                loads.append((load_tick, consumer_tick, pkt.addr + 6))
                readsites.append((read, read.index(pkt.addr + 7, 2), pkt.addr + 6))

    if len(immediates) != 4 or len(recurrence) != 1:
        raise ValueError("unexpected shared setup")
    for oid in immediates:
        owned_literal(model.ssa[oid], 1)
    writes = defaultdict(list)
    for tick, bundle in enumerate(program):
        for engine, slots in bundle.items():
            for slot in slots:
                effects, _ = slot_effects(engine, slot)
                for addr, width in effects:
                    for word in range(addr, addr + width):
                        writes[word].append(tick)
    for oid, calc_id in recurrence:
        literal = model.ssa[oid]
        if literal["srcs"] != [{"Imm": 9}]:
            raise ValueError("unexpected recurrence bias")
        old, _ = physical(literal)
        bias, tick = physical(model.ssa[calc_id])
        if old[0] != "const" or bias[0] != "-" or bias[2] != old[1]:
            raise ValueError("unexpected recurrence bias encoding")
        six = next(
            (
                slot[1]
                for t in range(tick)
                for slot in program[t].get("load", ())
                if slot[0] == "const" and slot[-1] == 6 and not any(t < w < tick for w in writes[slot[1]])
            ),
            None,
        )
        if six is None:
            raise ValueError("header-7 bias needs a live scalar 6")
        # The checked B=7 arm replaces 9-B with B xor 6 = 1.
        bias[:] = ["^", bias[1], bias[3], six]
    for start, use, addr in loads:
        if any(start < later < use for later in writes[addr]):
            raise ValueError("rebased source lane overwritten before XOR")
    for slot, index, address in readsites:
        slot[index] = address
    return dict(kernel, instrs=program), {
        "initial_immediates": sorted(immediates),
        "recurrence_immediates": sorted(recurrence),
        "lane_reads": len(readsites),
    }


def prove_recurrence():
    """Prove both headers' pointer and observed child word over arbitrary state."""
    import z3

    word = z3.BitVecSort(32)
    node, lazy = z3.BitVecs("node lazy", 32)
    mem = z3.Array("mem", word, word)
    branch = lazy & 1
    parity = (lazy ^ 0xB55A4F09) & 1
    for header in (7, 8):
        lane = header - 1
        old = header + node - 7
        new = header + node - lane
        old_next = 2 * old + (9 - header - branch)
        new_next = 2 * new + parity
        solver = z3.SolverFor("QF_AUFBV")
        solver.add(
            z3.Or(
                old + 7 != new + lane,
                old_next + 7 != new_next + lane,
                new != node + 1,
                new_next != 2 * node + 2 + parity,
                z3.Select(mem, old_next + 7) != z3.Select(mem, new_next + lane),
            )
        )
        if solver.check() != z3.unsat:
            raise ValueError("pointer or consumed load equivalence was not proved")


def combine(header7, header8):
    """Share the prefix, then dispatch before layout-dependent setup."""
    from itertools import takewhile

    seven, eight = header7["instrs"], header8["instrs"]
    prefix = [a for a, _ in takewhile(lambda ab: ab[0] == ab[1], zip(seven, eight))]
    used = set()
    for bundle in seven + eight:
        for engine, slots in bundle.items():
            if engine == "flow" and any(slot[0] not in ("add_imm", "vselect", "select") for slot in slots):
                raise ValueError("only unwrapped linear arms are supported")
            for slot in slots:
                writes, reads = slot_effects(engine, slot)
                for address, width in writes + reads:
                    used.update(range(address, address + width))
    spare = iter(a for a in reversed(range(SCRATCH_SIZE)) if a not in used)
    scratch, shift = next(spare), next(spare)
    prefix = deepcopy(prefix)
    mask = next(
        (slot[1] for bundle in prefix for slot in bundle.get("load", ()) if slot[0] == "const" and slot[-1] == 6), None
    )
    addr = next(
        (
            slot[1]
            for bundle in prefix
            for slot in bundle.get("flow", ())
            if slot[0] == "add_imm" and slot[2:] == [0, 4]
        ),
        None,
    )
    (forest,) = (
        slot[1] for bundle in prefix for slot in bundle.get("load", ()) if slot[0] == "load" and slot[2] == addr
    )
    tick = len(prefix) - 1
    if mask is None or len(prefix[tick].get("alu", ())) >= 12:
        raise ValueError("prefix has no spare ALU for header classifier")
    for a in (forest, mask):
        history = [
            (t, slot)
            for t, bundle in enumerate(prefix)
            for engine, slots in bundle.items()
            for slot in slots
            if any(start <= a < start + width for start, width in slot_effects(engine, slot)[0])
        ]
        if len(history) != 1 or history[0][0] >= tick:
            raise ValueError("header classifier source is not stable")
    # Specialize the exact startup collision only when its prior constants
    # are still physically available. Move 33 from FLOW to LOAD and generate
    # the existing constant 9 with one ALU (19 >> (4 < 6)).
    (old_flow,) = prefix[tick].get("flow", ())
    if old_flow[0] != "add_imm" or old_flow[2] != 0:
        raise ValueError("startup FLOW does not lower a literal")
    (old_load,) = (slot for slot in prefix[tick].get("load", ()) if slot[0] == "const" and slot[2] == 9)
    (source,) = (slot[1] for slot in prefix[tick - 1].get("load", ()) if slot[0] == "const" and slot[2] == 19)
    if any(len(prefix[t].get("alu", ())) >= SLOT_LIMITS["alu"] for t in (tick - 2, tick - 1, tick)):
        raise ValueError("startup has no spare ALU issue")
    if not any(slot == ["add_imm", addr, 0, 4] for slot in prefix[tick - 3].get("flow", ())):
        raise ValueError("startup header address was not defined at expected tick")
    for address, begin, last in ((addr, tick - 3, tick - 2), (mask, 0, tick - 1), (forest, 1, tick - 1)):
        for cycle in range(begin + 1, last):
            for engine, slots in prefix[cycle].items():
                if any(a <= address < a + width for slot in slots for a, width in slot_effects(engine, slot)[0]):
                    raise ValueError("startup literal or header was overwritten")
    prefix[tick - 2].setdefault("alu", []).append(["<", shift, addr, mask])
    prefix[tick - 1].setdefault("alu", []).append(["&", scratch, forest, mask])
    prefix[tick].setdefault("alu", []).append([">>", old_load[1], source, shift])
    prefix[tick]["load"][prefix[tick]["load"].index(old_load)] = ["const", old_flow[1], old_flow[3]]
    start = len(prefix)
    suffix8 = deepcopy(eight[start:])
    end_tick = len(eight) + len(seven) - start
    if suffix8[-1].get("flow"):
        raise ValueError("local rejoin needs a free terminal FLOW slot")
    suffix8[-1]["flow"] = [["jump", end_tick]]
    prefix[tick]["flow"] = [["cond_jump", scratch, len(eight)]]
    return dict(header7, instrs=prefix + suffix8 + seven[start:])


def main():
    import argparse
    import hashlib
    import json
    from pathlib import Path

    from scripts.study_bank_pointer import simulator_check

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("kernel", type=Path)
    parser.add_argument("ssa", type=Path)
    parser.add_argument(
        "--site", action="append", default=[], help="round:group, default all structurally matched sites"
    )
    parser.add_argument("--plan", type=Path, help="source-bound typed plan from count_bounds plan-parity")
    parser.add_argument("--plan-source", type=Path, help="fresh unplaced SSA used for the typed plan")
    parser.add_argument("--out", type=Path)
    args = parser.parse_args()
    raw_kernel, raw_graph = (p.read_bytes() for p in (args.kernel, args.ssa))
    digests = tuple(hashlib.sha256(raw).hexdigest() for raw in (raw_kernel, raw_graph))
    if digests != (
        "44c955eca6bc894580834b9df1a7bedc2d1615772e908f86e0a3bb052f6ffb23",
        "fce038573bfec9b82705babd42e80711b374167608e3097f7bed659fdca941d1",
    ):
        parser.error("this research witness requires the pinned graded 895 kernel and SSA pair")
    kernel, graph = map(json.loads, (raw_kernel, raw_graph))
    if args.plan is not None:
        from solver.count_bounds.parity_forward import discover, selection

        if args.site:
            parser.error("--site and --plan are mutually exclusive")
        plan_graph = graph if args.plan_source is None else json.loads(args.plan_source.read_text())
        requested = selection(json.loads(args.plan.read_text()), plan_graph)
        if args.plan_source is not None:
            pinned = {site.identity: site for site in discover(graph)}
            if any(site != pinned.get(tag) for tag, site in requested.items()):
                raise ValueError("unplaced plan and pinned realization disagree on virtual bindings")
        sites = set(requested)
    else:
        if args.plan_source is not None:
            parser.error("--plan-source requires --plan")
        requested = None
        sites = {tuple(map(int, site.split(":"))) for site in args.site} or None
    prove_recurrence()
    rebased, evidence = rebase_header7(kernel, graph)
    choices = {}
    seven, changes7, declines7 = specialize(rebased, graph, selected=sites, virtual_choices=choices)
    eight, changes8, declines8 = specialize(kernel, graph, selected=sites)
    if (changes7, declines7) != (changes8, declines8):
        raise ValueError("the two rebound layouts disagree on physical eligibility")
    if requested is not None:
        for tag, choice in choices.items():
            src = requested[tag]
            if (choice.restored_value, choice.parity_value, choice.parity_op, choice.removed_select, choice.fma_op) != (
                src.restored,
                src.parity,
                src.parity_op,
                src.select_op,
                src.fma_op,
            ):
                raise ValueError("physical parity rewrite disagrees with the typed plan")
    combined = combine(seven, eight)
    measured = simulator_check(combined["instrs"])
    print(
        json.dumps(
            {
                "header7": evidence,
                "freed_flow": [[*tag, tick] for tag, tick in sorted(changes7.items())],
                "declined": [[*tag, reason] for tag, reason in sorted(declines7.items())],
                "virtual_edges": [[*tag, *choice.edges()] for tag, choice in sorted(choices.items())],
                "physical_bundles": len(combined["instrs"]),
                "replay": measured,
            },
            indent=2,
        )
    )
    if args.out:
        args.out.write_text(json.dumps(combined) + "\n")


if __name__ == "__main__":
    main()
