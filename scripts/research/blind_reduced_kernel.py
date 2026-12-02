"""Build and schedule warm fragments from their semantic interfaces."""

from __future__ import annotations

import argparse
import json
import random
from collections import Counter, defaultdict
from dataclasses import dataclass
from pathlib import Path

from upstream.tests.frozen_problem import DebugInfo, Machine, SCRATCH_SIZE, SLOT_LIMITS, VLEN


ENGINES = ("alu", "valu", "load", "store", "flow")
PROFILES = {
    "full": {engine: SLOT_LIMITS[engine] for engine in ENGINES},
    "half": dict(zip(ENGINES, (6, 3, 1, 1, 1), strict=True)),
}
ZERO = "zero"
PACKETS = "packet_pointers"
PARENT_STATE = "parent_state"
BRANCH = "branch_bits"
PACKET_COUNT = 4
ROUTE_HASH = "deferred_hash"
LEFT_CHILD = "left_child"
RIGHT_CHILD = "right_child"
BANK_ORIGIN = "bank_origin"
COVER = "cover_words"


@dataclass(frozen=True)
class Port:
    value: str
    width: int = VLEN
    offset: int = 0

    def lane(self, lane: int) -> Port:
        if not 0 <= lane < self.width:
            raise ValueError((self, lane))
        return Port(self.value, 1, self.offset + lane)

    def words(self):
        return ((self.value, i) for i in range(self.offset, self.offset + self.width))

    def address(self, addresses):
        start, *rest = (addresses[word] for word in self.words())
        if any(address != start + i for i, address in enumerate(rest, start=1)):
            raise ValueError(f"non-contiguous instruction operand {self}")
        return start


@dataclass(frozen=True)
class Op:
    engine: str
    opcode: str
    out: Port
    args: tuple[Port, ...]
    immediate: int | None = None

    def __post_init__(self):
        if self.opcode == "vstore":
            widths = (0, 1, VLEN)
        elif self.opcode in {"vbroadcast", "vload"}:
            widths = (VLEN, 1)
        elif self.engine == "valu" or self.opcode == "vselect":
            widths = (VLEN,) * (1 + len(self.args))
        else:
            widths = (1,) * (1 + len(self.args))
        if (self.out.width, *(arg.width for arg in self.args)) != widths:
            raise ValueError(f"invalid register widths for {self}")

    def slot(self, addresses):
        args = tuple(port.address(addresses) for port in self.args)
        suffix = () if self.immediate is None else (self.immediate,)
        dest = (self.out.address(addresses),) if self.out.width else ()
        return (self.opcode, *dest, *args, *suffix)


@dataclass(frozen=True)
class Choice:
    out: Port
    forms: dict[str, list[Op]]


class Form:
    """A native lowering with explicit scalar, vector, and lane ports."""

    def __init__(self, name):
        self.name = name
        self.ops = []

    def emit(self, engine, opcode, *args, width=VLEN, out=None, immediate=None):
        result = out or Port(f"{self.name}:{len(self.ops)}", width)
        self.ops.append(Op(engine, opcode, result, args, immediate))
        return result


class Kernel:
    def __init__(self):
        self.inputs = {}
        self.choices = []
        self.outputs = ()
        self.effects = ()
        self.constant_cache = {}

    def choice(self, out, **forms):
        self.choices.append(Choice(out, {name: form.ops for name, form in forms.items()}))
        return out

    def const(self, value, *, vector=True):
        key = (value, vector)
        if key not in self.constant_cache:
            out = Port(f"{'vector' if vector else 'scalar'}_const_{value}", VLEN if vector else 1)
            if vector:
                form = Form(out.value)
                form.emit("valu", "vbroadcast", self.const(value, vector=False), out=out)
                self.choice(out, vbroadcast=form)
            else:
                form = Form(out.value)
                form.emit("load", "const", out=out, immediate=value)
                self.choice(out, load=form)
            self.constant_cache[key] = out
        return self.constant_cache[key]

    def lanewise(self, name, opcode, *args):
        out = Port(name)
        vector, scalar = Form(name + ".valu"), Form(name + ".alu")
        vector.emit("valu", opcode, *args, out=out)
        forms = {"valu": vector}
        if opcode != "multiply_add":
            for i in range(VLEN):
                scalar.emit("alu", opcode, *(port.lane(i) for port in args), out=out.lane(i))
            forms["alu"] = scalar
        return self.choice(out, **forms)


def scalar_binary(kernel, name, opcode, a, b):
    out = Port(name, 1)
    scalar = Form(name)
    scalar.emit("alu", opcode, a, b, out=out)
    return kernel.choice(out, alu=scalar)


def scalar_add_const(kernel, name, inp, constant):
    out = Port(name, 1)
    add = Form(name + ".alu")
    add.emit("alu", "+", inp, kernel.const(constant, vector=False), out=out)
    immediate = Form(name + ".flow")
    immediate.emit("flow", "add_imm", inp, immediate=constant, out=out)
    return kernel.choice(out, alu=add, add_imm=immediate)


def scalar_mux(kernel, out, bit, left, right):
    select = Form(out.value + ".select")
    select.emit("flow", "select", bit, right, left, out=out)
    arithmetic = Form(out.value + ".arithmetic")
    delta = arithmetic.emit("alu", "-", right, left, width=1)
    step = arithmetic.emit("alu", "*", bit, delta, width=1)
    arithmetic.emit("alu", "+", left, step, out=out)
    return kernel.choice(out, select=select, arithmetic=arithmetic)


def warm_packet():
    """Each independent packet holds the left, right, and parent word at offsets 0..2."""
    kernel = Kernel()
    for name in (PACKETS, PARENT_STATE, BRANCH):
        kernel.inputs[name] = [0] * PACKET_COUNT
    ptr, state, bit = (Port(name, PACKET_COUNT) for name in (PACKETS, PARENT_STATE, BRANCH))
    roots, children = [], []
    for i in range(PACKET_COUNT):
        data = Port(f"packet_{i}")
        load = Form(data.value)
        load.emit("load", "vload", ptr.lane(i), out=data)
        kernel.choice(data, vload=load)

        mixed = Port(f"parent_xor_{i}", 1)
        mix = Form(mixed.value)
        mix.emit("alu", "^", state.lane(i), data.lane(2), out=mixed)
        roots.append(kernel.choice(mixed, xor=mix))
        children.append(scalar_mux(kernel, Port(f"child_{i}", 1), bit.lane(i), data.lane(0), data.lane(1)))
    kernel.outputs = tuple(roots + children)
    return kernel


def bank_route(handoff=False):
    """Route a deferred hash using its low bit and optionally publish a cover."""
    kernel = Kernel()
    for name in (ROUTE_HASH, LEFT_CHILD, RIGHT_CHILD):
        kernel.inputs[name] = [0] * VLEN
    hashed, left, right = (Port(name) for name in (ROUTE_HASH, LEFT_CHILD, RIGHT_CHILD))
    bit = kernel.lanewise("route_bit", "&", hashed, kernel.const(1))
    selected = Port("selected_child")
    select = Form(selected.value + ".flow")
    select.emit("flow", "vselect", bit, right, left, out=selected)
    arithmetic = Form(selected.value + ".fma")
    delta = arithmetic.emit("valu", "-", right, left)
    arithmetic.emit("valu", "multiply_add", bit, delta, left, out=selected)
    node = kernel.choice(selected, vselect=select, fma=arithmetic)
    kernel.outputs = (kernel.lanewise("routed_xor", "^", hashed, node),)
    if handoff:
        kernel.inputs.update({BANK_ORIGIN: [0], COVER: [0] * VLEN})
        origin = scalar_add_const(kernel, "cover_left", Port(BANK_ORIGIN, 1), -1)
        cover_bit = scalar_binary(kernel, "cover_bit", "&", hashed.lane(0), kernel.const(1, vector=False))
        address = scalar_binary(kernel, "cover_address", "+", origin, cover_bit)
        effect = Port("new_owner", 0)
        store = Form(effect.value)
        store.emit("store", "vstore", address, Port(COVER), out=effect)
        kernel.effects = (kernel.choice(effect, vstore=store),)
    return kernel


def schedule(
    kernel, caps, seconds, *, final_forms=None, workers=8, issue_window=None, input_windows=None, output_windows=None
):
    """Joint native choice, conditional DCE, lane readiness and resource scheduling.

    The optional port bounds are inclusive absolute issue cycles. An input bound
    constrains each read. An output bound constrains the writer, whose value is
    visible from the next cycle. The returned span is measured from the anchor.
    """
    from ortools.sat.python import (
        cp_model,
    )  # lazy: OR-Tools must not load at import (tests/test_no_toplevel_ortools.py)

    model = cp_model.CpModel()
    input_windows = input_windows or {}
    output_windows = output_windows or {}
    if input_windows.keys() - {
        (name, lane) for name, lanes in kernel.inputs.items() for lane in range(len(lanes))
    } or output_windows.keys() - {word for port in kernel.outputs for word in port.words()}:
        raise ValueError("timing bounds must refer to declared input or output lanes")
    if issue_window is None:
        start = 0
        releases = (first for windows in (input_windows, output_windows) for first, _ in windows.values())
        latest_release = max(0, max(releases, default=0))
        # Idle bundles at or after the last release can be removed without
        # breaking unit dependencies or port bounds.
        stop = latest_release + sum(max(map(len, site.forms.values())) for site in kernel.choices)
    else:
        start, stop = issue_window.start, issue_window.stop
    makespan = model.new_int_var(start + 1, stop, "finish")
    readiness = {
        word: model.new_int_var(start + 1, stop, f"ready:{word}")
        for site in kernel.choices
        for word in site.out.words()
    }
    if output_windows.keys() - readiness.keys():
        raise ValueError("an output write window requires a fragment writer for that lane")
    demand = defaultdict(list)
    intervals = defaultdict(list)
    used = {}
    candidates = {}
    final_forms = final_forms or {}

    for site in kernel.choices:
        name = site.out.value
        used[name] = model.new_bool_var(f"needed:{name}")
        options = site.forms if name not in final_forms else {final_forms[name]: site.forms[final_forms[name]]}
        selected = []
        for form, ops in options.items():
            alt = (name, form)
            chosen = model.new_bool_var(f"{name}.{form}")
            selected.append(chosen)
            clocks = [model.new_int_var(start, stop - 1, f"{name}.{form}:{i}") for i in range(len(ops))]
            candidates[alt] = chosen, list(zip(clocks, ops, strict=True))
            writers = {}
            for time, op in candidates[alt][1]:
                for word in op.out.words():
                    if word in writers:
                        raise ValueError(f"multiple writes to {word} in {alt}")
                    writers[word] = time
            external = set()
            for time, op in candidates[alt][1]:
                model.add(time + 1 <= makespan).only_enforce_if(chosen)
                intervals[op.engine].append(
                    model.new_optional_fixed_size_interval_var(
                        time,
                        1,
                        chosen,
                        f"slot:{time.name}",
                    )
                )
                external_words = set()
                internal_clocks = set()
                for port in op.args:
                    for word in port.words():
                        if word in writers:
                            internal_clocks.add(writers[word])
                        elif word in input_windows:
                            first, last = input_windows[word]
                            model.add(time >= first).only_enforce_if(chosen)
                            model.add(time <= last).only_enforce_if(chosen)
                        elif port.value not in kernel.inputs:
                            external.add(port.value)
                            external_words.add(word)
                for writer in sorted(internal_clocks, key=lambda clock: clock.index):
                    model.add(time >= writer + 1).only_enforce_if(chosen)
                for word in sorted(external_words):
                    model.add(time >= readiness[word]).only_enforce_if(chosen)
            for value in sorted(external):
                demand[value].append(chosen)
            for word in site.out.words():
                model.add(readiness[word] == writers[word] + 1).only_enforce_if(chosen)
        model.add(sum(selected) == used[name])

    roots = {port.value for port in kernel.outputs + kernel.effects}
    for name, active in used.items():
        readers = demand[name]
        if name in roots:
            model.add(active == 1)
        else:
            model.add_max_equality(active, readers or [0])
    for word, (first, last) in output_windows.items():
        model.add(readiness[word] >= first + 1)
        model.add(readiness[word] <= last + 1)
    if issue_window is None:
        for engine, slots in intervals.items():
            model.add_cumulative(slots, [1] * len(slots), caps[engine])
    else:
        issue_window.add_capacity(model, intervals, caps)
    model.minimize(makespan)
    solver = cp_model.CpSolver()
    solver.parameters.max_time_in_seconds = seconds
    solver.parameters.num_workers = workers
    solver.parameters.random_seed = 0
    status = solver.solve(model)
    result = {"status": solver.status_name(status)}
    if status not in (cp_model.OPTIMAL, cp_model.FEASIBLE):
        if issue_window is None:
            result["lower"] = int(solver.best_objective_bound)
        return result, None
    result["lower"] = int(solver.best_objective_bound) - start
    selected = {
        alt: [(solver.value(t), op) for t, op in timed]
        for alt, (chosen, timed) in candidates.items()
        if solver.value(chosen)
    }
    result["cycles"] = solver.value(makespan) - start
    return result, selected


def warm_layout(pointer=1, state=9, predicate=17, parent_xor=25, child=33):
    """Pin the five warm ABI ranges to even lanes of eight-word blocks."""
    pins = {}
    reserved = set()
    for base, port in zip(
        (pointer, state, predicate, parent_xor, child),
        (PACKETS, PARENT_STATE, BRANCH, "parent_xor", "child"),
        strict=True,
    ):
        reserved.update(range(base, base + VLEN))
        for i in range(PACKET_COUNT):
            word = (port, i) if port in (PACKETS, PARENT_STATE, BRANCH) else (f"{port}_{i}", 0)
            pins[word] = base + 2 * i
    return pins, reserved


def allocate(sizes, layout):
    pins, reserved = layout or ({}, set())
    addresses = {(ZERO, 0): 0, **pins}
    occupied = reserved | set(addresses.values())
    if len(set(addresses.values())) != len(addresses) or min(occupied) < 0:
        raise ValueError("pinned scratch words must be distinct and nonnegative")
    for name, width in sizes.items():
        words = list(Port(name, width).words())
        mapped = sum(word in addresses for word in words)
        if mapped == width:
            continue
        if mapped:
            raise ValueError(f"partial scratch pinning of {name}")
        base = next(
            (base for base in range(SCRATCH_SIZE - width + 1) if occupied.isdisjoint(range(base, base + width))), None
        )
        if base is None:
            raise ValueError(f"cannot allocate {name} within {SCRATCH_SIZE} scratch words")
        block = range(base, base + width)
        addresses.update(zip(words, block, strict=True))
        occupied.update(block)
    if max(occupied) >= SCRATCH_SIZE:
        raise ValueError("reserved scratch exceeds machine limit")
    return addresses


class ScratchPlacementError(ValueError):
    def __init__(self, status):
        super().__init__(status)
        self.status = status


def allocate_warm_lifetimes(lifetimes, budget, seconds, layout=None, *, independent_words=()):
    """Pack a fixed program against ABI ports or five disjoint stride-two spans.

    A caller may identify independently addressed scalar result words even
    when they share a logical choice with other results.
    """
    from ortools.sat.python import (
        cp_model,
    )  # lazy: OR-Tools must not load at import (tests/test_no_toplevel_ortools.py)

    model = cp_model.CpModel()
    abi, _ = warm_layout()
    places = {}
    bank_offsets = defaultdict(dict)
    port_width = 2 * (PACKET_COUNT - 1) + 1
    if layout is None and budget < 1 + 5 * port_width:
        # The five port spans cannot overlap, and address zero is reserved.
        raise ScratchPlacementError("INFEASIBLE")
    zero_word = (ZERO, 0)
    first_address = int(layout is None or zero_word in lifetimes)
    if zero_word in lifetimes:
        places[zero_word] = model.new_constant(0)
    for word in lifetimes:
        if word == zero_word:
            continue
        if word in independent_words:
            bank_offsets[f"scalar:{word}"][word] = 0
        elif word in abi:
            bank, offset = divmod(abi[word] - 1, VLEN)
            bank_offsets[f"abi_{bank}"][word] = offset
        else:
            bank_offsets[word[0]][word] = word[1]
    spans = []
    for bank, offsets in sorted(bank_offsets.items()):
        width = max(offsets.values()) + 1
        if budget - width < first_address:
            raise ScratchPlacementError("INFEASIBLE")
        base = model.new_int_var(first_address, budget - width, f"address:{bank}")
        places.update((word, base + offset) for word, offset in offsets.items())
        if layout is None and bank.startswith("abi_"):
            spans.append(model.new_fixed_size_interval_var(base, port_width, f"port:{bank}"))
    if layout is None:
        model.add_no_overlap(spans)
    else:
        pins, _ = layout
        for word, address in pins.items():
            model.add(places[word] == address)
    timers = []
    positions = []
    for word, (start, end) in lifetimes.items():
        timers.append(model.new_fixed_size_interval_var(start, end - start, f"live:{word}"))
        positions.append(model.new_fixed_size_interval_var(places[word], 1, f"location:{word}"))
    model.add_no_overlap_2d(timers, positions)
    solver = cp_model.CpSolver()
    solver.parameters.num_workers = 1
    solver.parameters.max_time_in_seconds = seconds
    status = solver.solve(model)
    if status not in (cp_model.OPTIMAL, cp_model.FEASIBLE):
        raise ScratchPlacementError(solver.status_name(status))
    return {(ZERO, 0): 0, **{word: solver.value(place) for word, place in places.items()}}


def compile_bundles(kernel, plan, caps, cycles, layout=None, scratch_budget=None, seconds=30, *, independent_words=()):
    """Assign disjoint scratch slices and check issue/precedence before ISA replay."""
    ops = [(time, op) for timed in plan.values() for time, op in timed]
    sizes = {name: len(values) for name, values in kernel.inputs.items()}
    writers = {word: -1 for name, values in kernel.inputs.items() for word in Port(name, len(values)).words()}
    for time, op in ops:
        if op.out.width:
            sizes[op.out.value] = max(sizes.get(op.out.value, 0), op.out.offset + op.out.width)
        for word in op.out.words():
            if word in writers:
                raise ValueError(f"duplicate assignment to {word}")
            writers[word] = time
    last_read = {}
    for time, op in ops:
        for arg in op.args:
            if any(writers[word] >= time for word in arg.words()):
                raise ValueError(f"read before commit at {time}: {op}")
            for word in arg.words():
                last_read[word] = max(last_read.get(word, -1), time)
    for port in kernel.outputs:
        for word in port.words():
            last_read[word] = cycles
    lifetimes = {}
    for word, time in writers.items():
        if time >= 0 or word in last_read:
            commit = time + 1
            lifetimes[word] = (commit, max(commit + 1, last_read.get(word, -1) + 1))
    addresses = (
        allocate(sizes, layout)
        if scratch_budget is None
        else allocate_warm_lifetimes(lifetimes, scratch_budget, seconds, layout, independent_words=independent_words)
    )
    allocations = defaultdict(list)
    for word, interval in lifetimes.items():
        allocations[addresses[word]].append(interval)
    for intervals in allocations.values():
        ordered = sorted(intervals)
        if any(a[1] > b[0] for a, b in zip(ordered, ordered[1:])):
            raise ValueError("physical scratch assignments overlap in time")
    bundles = [{} for _ in range(cycles)]
    for time, op in ops:
        slots = bundles[time].setdefault(op.engine, [])
        slots.append(op.slot(addresses))
        if len(slots) > caps[op.engine]:
            raise ValueError(f"capacity exceeded at {time}: {op.engine}")
    scratch = {
        "extent_words": max(allocations) + 1,
        "touched_words": len(allocations),
        "peak_live_words": max(
            sum(writers[word] < boundary <= read for word, read in last_read.items()) for boundary in range(cycles + 1)
        ),
    }
    return bundles, addresses, scratch


class BoundaryMachine(Machine):
    def __init__(self, memory, bundles, readable, writable):
        super().__init__(memory, bundles, DebugInfo({}))
        self.readable = readable
        self.writable = writable

    def load(self, core, opcode, *args):
        if opcode != "const":
            address = core.scratch[args[1] + (args[2] if opcode == "load_offset" else 0)]
            width = VLEN if opcode == "vload" else 1
            if any(i not in self.readable for i in range(address, address + width)):
                raise ValueError(f"load outside the boundary: {address}..{address + width}")
        super().load(core, opcode, *args)

    def store(self, core, opcode, *args):
        address = core.scratch[args[0]]
        width = VLEN if opcode == "vstore" else 1
        if any(i not in self.writable for i in range(address, address + width)):
            raise ValueError(f"store outside the boundary: {address}..{address + width}")
        super().store(core, opcode, *args)


def replay(kernel, bundles, addresses, memory, inputs, readable, writable=(), expected_memory=None):
    machine = BoundaryMachine(memory, bundles, readable, writable)
    scratch = machine.cores[0].scratch
    for name, init in kernel.inputs.items():
        for word, value in zip(Port(name, len(init)).words(), inputs.get(name, init), strict=True):
            scratch[addresses[word]] = value
    machine.run()
    if machine.mem != (memory if expected_memory is None else expected_memory):
        raise ValueError("final memory differs from the semantic boundary")
    return tuple(tuple(scratch[addresses[word]] for word in port.words()) for port in kernel.outputs)


def check_warm_packet(kernel, bundles, addresses, cases):
    rng = random.Random(0)
    example = None
    for case in range(cases):
        memory = [rng.getrandbits(32) for _ in range(VLEN * (PACKET_COUNT + 1))]
        pointers = [1 + VLEN * i for i in range(PACKET_COUNT)]
        if case % 3 == 1:
            pointers = [rng.randrange(len(memory) - VLEN + 1)] * PACKET_COUNT
        elif case % 3 == 2:
            pointers = [rng.randrange(len(memory) - VLEN + 1) for _ in range(PACKET_COUNT)]
        state = [rng.getrandbits(32) for _ in pointers]
        bits = [((case + 10) >> i) & 1 for i in range(PACKET_COUNT)]
        inputs = {PACKETS: pointers, PARENT_STATE: state, BRANCH: bits}
        readable = {word for address in pointers for word in range(address, address + VLEN)}
        groups = replay(kernel, bundles, addresses, memory, inputs, readable)
        actual = [word[0] for word in groups]
        roots = [value ^ memory[ptr + 2] for value, ptr in zip(state, pointers, strict=True)]
        children = [memory[ptr + bit] for ptr, bit in zip(pointers, bits, strict=True)]
        if actual != roots + children:
            raise ValueError(f"warm packet replay failed on case {case}: {actual}")
        if example is None:
            example = {
                **inputs,
                "packet_words": [memory[p : p + VLEN] for p in pointers],
                "parent_xors": roots,
                "selected_children": children,
            }
    return example


def check_bank_route(kernel, bundles, addresses, cases):
    rng = random.Random(0)
    example = None
    for case in range(cases):
        h, l, r = ([rng.getrandbits(32) for _ in range(VLEN)] for _ in range(3))
        h[0] = (h[0] & ~1) | (case & 1)
        inputs = {ROUTE_HASH: h, LEFT_CHILD: l, RIGHT_CHILD: r}
        memory = [rng.getrandbits(32) for _ in range(4 * VLEN)]
        expected_memory = memory.copy()
        writable = ()
        if kernel.effects:
            base = rng.randrange(1, len(memory) - VLEN + 1)
            cover = [rng.getrandbits(32) for _ in h]
            inputs.update({BANK_ORIGIN: [base], COVER: cover})
            start = base - 1 + (h[0] & 1)
            writable = range(start, start + VLEN)
            expected_memory[start : start + VLEN] = cover
        (actual,) = replay(kernel, bundles, addresses, memory, inputs, (), writable, expected_memory)
        expected = tuple(v ^ (right if v & 1 else left) for v, left, right in zip(h, l, r, strict=True))
        if actual != expected:
            raise ValueError(f"bank route replay failed on case {case}: {actual}")
        if example is None:
            example = {**inputs, "routed_xor": actual}
            if kernel.effects:
                example["cover_destination"] = list(writable)
                example["memory_before"] = memory
                example["memory_after"] = expected_memory
    return example


BENCHMARKS = {
    "warm-packet": (warm_packet, check_warm_packet),
    "bank-route": (bank_route, check_bank_route),
    "bank-handoff": (lambda: bank_route(handoff=True), check_bank_route),
}


def run(
    benchmark,
    profile,
    seconds,
    cases,
    *,
    workers=8,
    final_forms=None,
    emit_program=False,
    layout=None,
    scratch_budget=None,
):
    build, check = BENCHMARKS[benchmark]
    kernel = build()
    caps = PROFILES[profile]
    result, plan = schedule(kernel, caps, seconds, workers=workers, final_forms=final_forms)
    result["resources"] = caps
    if plan is None:
        return result
    try:
        bundles, addresses, scratch = compile_bundles(
            kernel, plan, caps, result["cycles"], layout=layout, scratch_budget=scratch_budget, seconds=seconds
        )
    except ScratchPlacementError as exc:
        result["unplaced_cycles"] = result.pop("cycles")
        result["placement_status"] = exc.status
        return result
    witness = check(kernel, bundles, addresses, cases)
    counts = Counter(op.engine for timed in plan.values() for _, op in timed)
    result.update(
        issues={engine: counts[engine] for engine in ENGINES},
        scratch=scratch,
        tested=cases,
        example=witness,
        forms=dict(sorted(plan)),
    )
    if emit_program:
        result["program"] = {
            "bundles": bundles,
            "scratch_inputs": {
                name: {"addresses": [addresses[word] for word in Port(name, len(values)).words()], "default": values}
                for name, values in kernel.inputs.items()
            },
            "scratch_outputs": [
                {"name": port.value, "addresses": [addresses[word] for word in port.words()]} for port in kernel.outputs
            ],
        }
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--benchmark", choices=BENCHMARKS, default="warm-packet")
    parser.add_argument("--profile", choices=["both", *PROFILES], default="both")
    parser.add_argument("--seconds", type=float, default=30)
    parser.add_argument("--workers", type=int, default=8)
    parser.add_argument("--cases", type=int, default=1024)
    parser.add_argument("--emit-program", action="store_true")
    layout = parser.add_mutually_exclusive_group()
    layout.add_argument("--stride-two", action="store_true", help="pin warm ABI ports to standard stride-two ranges")
    layout.add_argument("--scratch-budget", type=int, help="compact stride-two warm ABI under this scratch limit")
    parser.add_argument("--out", type=Path)
    args = parser.parse_args()
    if args.cases < 1:
        parser.error("--cases must be positive")
    if (args.stride_two or args.scratch_budget is not None) and args.benchmark != "warm-packet":
        parser.error("layout options require the warm-packet benchmark")
    if args.scratch_budget is not None and not 1 <= args.scratch_budget <= SCRATCH_SIZE:
        parser.error(f"--scratch-budget must be in 1..{SCRATCH_SIZE}")
    profiles = PROFILES if args.profile == "both" else (args.profile,)
    result = {
        profile: run(
            args.benchmark,
            profile,
            args.seconds,
            args.cases,
            workers=args.workers,
            emit_program=args.emit_program,
            layout=warm_layout() if args.stride_two else None,
            scratch_budget=args.scratch_budget,
        )
        for profile in profiles
    }
    report = json.dumps(result, indent=2) + "\n"
    if args.out:
        args.out.write_text(report)
    else:
        print(report, end="")


if __name__ == "__main__":
    main()
