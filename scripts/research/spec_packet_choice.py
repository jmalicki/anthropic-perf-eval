"""Infer optional native packet reads from read-only scalar SSA fragments."""

from collections import Counter
from dataclasses import dataclass
from itertools import product
from math import prod

from upstream.tests.frozen_problem import SCRATCH_SIZE, SLOT_LIMITS, VLEN
from solver.count_bounds.fragment_memory import EntryWord, FragmentMemory
from solver.count_bounds.literal_fragment import Fragment, Statement, Word, compile_literal
from solver.count_bounds.memory_effects import Base, Case

from .blind_reduced_kernel import (
    Form,
    Kernel,
    Port,
    ScratchPlacementError,
    compile_bundles,
    schedule,
)


@dataclass(frozen=True)
class Packet:
    selected: Word
    fixed: Word
    base: Word
    bit: Word
    offset: int


def _permitted(memory, ports, packet, case_limit):
    # Only the same immutable entry pointer suffices to prove coverage
    # independently of concrete pointer values or aliasing with other reads.
    if memory.entry_bases.get(packet.base) != EntryWord("scratch", ports[packet.base]):
        return False

    def references_base(address):
        if isinstance(address, Case):
            return any(references_base(arm) for arm in address.arms)
        return isinstance(address, Base) and address.name == packet.base

    regions = tuple(region for region in (*memory.reads.values(), *memory.readable) if references_base(region.address))
    axes = {}

    def register(address):
        if isinstance(address, Case):
            width = memory.axes.get(address.key)
            if type(width) is not int or width != len(address.arms) or width <= 0:
                return False
            axes[address.key] = width
            return all(register(arm) for arm in address.arms)
        return True

    if not all(register(region.address) for region in regions) or prod(axes.values()) > case_limit:
        return False
    wanted = set(range(VLEN))
    for arms in product(*(range(width) for width in axes.values())):
        assignment = dict(zip(axes, arms, strict=True))
        covered = set()
        for region in regions:
            address = region.address
            while isinstance(address, Case):
                address = address.arms[assignment[address.key]]
            if isinstance(address, Base) and address.name == packet.base:
                if type(address.offset) is not int or type(region.width) is not int or region.width <= 0:
                    return False
                covered.update(range(max(0, address.offset), min(VLEN, address.offset + region.width)))
        if not wanted <= covered:
            return False
    return True


def _live_words(fragment):
    live = set(fragment.outputs)
    for op in reversed(fragment.statements):
        if live.intersection(op.outputs):
            live.update(op.inputs)
    return live


def infer_packets(
    fragment: Fragment,
    ports: dict[Word, int],
    memory: FragmentMemory,
    *,
    boolean_inputs: frozenset[Word] = frozenset(),
    case_limit: int = 4096,
) -> tuple[Packet, ...]:
    """Find live load pairs using the declared Boolean scratch inputs."""
    if any(op.opcode == "store" for op in fragment.statements):
        # A store can affect an observed word even when the widened span is
        # readable. The read-only scheduler does not carry memory ordering.
        return ()
    live = _live_words(fragment)
    loads = [op for op in fragment.statements if op.opcode == "load" and op.outputs[0] in live]
    definitions = {word: op for op in fragment.statements for word in op.outputs}
    used = set()
    packets = []
    for selected in loads:
        address = definitions.get(selected.inputs[0])
        if address is None or address.opcode != "add" or selected.outputs[0] in used:
            continue
        for base, bit in (address.inputs, address.inputs[::-1]):
            if base == bit or base not in fragment.inputs or bit not in fragment.inputs or bit not in boolean_inputs:
                continue
            for fixed in loads:
                if fixed is selected or fixed.outputs[0] in used:
                    continue
                offset = definitions.get(fixed.inputs[0])
                if (
                    offset is None
                    or offset.opcode != "offset"
                    or offset.inputs != (base,)
                    or not 0 <= offset.immediate < VLEN
                ):
                    continue
                packet = Packet(selected.outputs[0], fixed.outputs[0], base, bit, offset.immediate)
                if _permitted(memory, ports, packet, case_limit):
                    packets.append(packet)
                    used.update((packet.selected, packet.fixed))
                    break
            else:
                continue
            break
    return tuple(packets)


def _native(form, op, values):
    args = tuple(values[word] for word in op.inputs)
    (out,) = (values[word] for word in op.outputs)
    match op.opcode:
        case "constant":
            form.emit("load", "const", out=out, immediate=op.immediate)
        case "offset":
            form.emit("flow", "add_imm", *args, out=out, immediate=op.immediate)
        case "load":
            form.emit("load", "load", *args, out=out)
        case "select":
            form.emit("flow", "select", *args, out=out)
        case "add" | "and" | "xor":
            form.emit("alu", {"add": "+", "and": "&", "xor": "^"}[op.opcode], *args, out=out)
        case _:
            raise ValueError(f"unsupported scalar statement {op}")


def lower_choices(fragment, ports, memory, *, boolean_inputs, allow_packet=True):
    """Build the native choice graph independently of scheduling and scratch placement."""
    definitions = {}
    defined = set(fragment.inputs)
    arity = {"constant": 0, "offset": 1, "load": 1, "add": 2, "xor": 2, "and": 2, "select": 3}
    if len(defined) != len(fragment.inputs) or not fragment.outputs:
        raise ValueError("fragment requires distinct inputs and at least one output")
    for op in fragment.statements:
        if (
            len(op.outputs) != 1
            or op.opcode not in arity
            or len(op.inputs) != arity[op.opcode]
            or not set(op.inputs) <= defined
            or op.outputs[0] in defined
        ):
            raise ValueError(f"invalid scalar SSA statement {op}")
        definitions[op.outputs[0]] = op
        defined.add(op.outputs[0])
    if not set(fragment.outputs) <= defined:
        raise ValueError("undefined output")

    live = _live_words(fragment)
    definitions = {word: op for word, op in definitions.items() if word in live}
    kernel = Kernel()
    values = {}
    for index, word in enumerate((*fragment.inputs, *definitions)):
        values[word] = Port(f"ssa/{index}", 1)
        if word in fragment.inputs:
            kernel.inputs[values[word].value] = [0]
    packets = infer_packets(fragment, ports, memory, boolean_inputs=boolean_inputs) if allow_packet else ()
    groups = {}
    for index, packet in enumerate(packets):
        group = Port(f"pair/{index}", 2)
        groups[packet.selected] = group
        values[packet.selected], values[packet.fixed] = group.lane(0), group.lane(1)
    paired = {word for packet in packets for word in (packet.selected, packet.fixed)}
    for word, op in definitions.items():
        if word not in paired:
            out = values[word]
            form = Form(out.value)
            _native(form, op, values)
            kernel.choice(out, scalar=form)
    for packet in packets:
        out = groups[packet.selected]
        direct = Form(out.value + "/direct")
        for word in (packet.selected, packet.fixed):
            _native(direct, definitions[word], values)
        muxes = {}
        for method in ("flow", "alu"):
            form = Form(out.value + "/" + method)
            vector = form.emit("load", "vload", values[packet.base])
            bit = values[packet.bit]
            left, right = vector.lane(0), vector.lane(1)
            if method == "flow":
                form.emit("flow", "select", bit, right, left, out=out.lane(0))
            else:
                delta = form.emit("alu", "-", right, left, width=1)
                scaled = form.emit("alu", "*", bit, delta, width=1)
                form.emit("alu", "+", left, scaled, out=out.lane(0))
            root = vector.lane(packet.offset)
            # Write the fixed word to the same logical output as the direct
            # form. The scalar ISA copy consumes one ALU slot.
            form.emit("alu", "|", root, root, out=out.lane(1))
            muxes["packet_" + method] = form
        kernel.choice(out, direct=direct, **muxes)
    kernel.outputs = tuple(values[word] for word in fragment.outputs)
    return kernel, values, groups


def compile_choices(
    fragment: Fragment,
    ports: dict[Word, int],
    memory: FragmentMemory,
    scratch_size: int,
    capacities: dict[str, int],
    *,
    boolean_inputs: frozenset[Word] = frozenset(),
    allow_packet: bool = True,
    seconds: float = 10,
):
    """Choose native forms for a scalar fragment with fixed scratch ports.

    The caller guarantees that each named Boolean scratch input actually
    contains 0 or 1. Memory case axes are independent of scratch operands.
    Timing is optimized before scratch allocation. Results are exact for the
    inferred candidates when the bound closes and that witness fits.
    """
    if (
        set(ports) != set(fragment.inputs + fragment.outputs)
        or len(set(ports.values())) != len(ports)
        or type(scratch_size) is not int
        or not 0 < scratch_size <= SCRATCH_SIZE
        or any(type(addr) is not int or not 0 <= addr < scratch_size for addr in ports.values())
    ):
        raise ValueError("every port needs a distinct physical word in scratch")
    limits = {engine: limit for engine, limit in SLOT_LIMITS.items() if engine != "debug"}
    if capacities.keys() != limits.keys() or any(
        type(capacity) is not int or not 1 <= capacity <= limits[engine] for engine, capacity in capacities.items()
    ):
        raise ValueError("invalid engine capacities")
    if not boolean_inputs <= set(fragment.inputs):
        raise ValueError("Boolean inputs must be declared scratch inputs")

    if any(op.opcode == "store" for op in fragment.statements):
        program = compile_literal(fragment, ports, scratch_size, capacities)
        return {"status": "LITERAL_STORE_FALLBACK", "cycles": len(program)}, program

    kernel, values, groups = lower_choices(
        fragment,
        ports,
        memory,
        boolean_inputs=boolean_inputs,
        allow_packet=allow_packet,
    )
    if not kernel.choices:
        return {"status": "OPTIMAL", "lower": 0, "cycles": 0, "packets": 0, "forms": {}}, []
    result, plan = schedule(kernel, capacities, seconds, workers=1)
    result["packets"] = len(groups)
    if plan is None:
        return result, None
    live_words = {word for output in kernel.outputs for word in output.words()}
    live_words.update(word for timed in plan.values() for _, op in timed for port in op.args for word in port.words())
    pins = {
        next(values[word].words()): address
        for word, address in ports.items()
        if next(values[word].words()) in live_words
    }
    try:
        program, _, scratch = compile_bundles(
            kernel,
            plan,
            capacities,
            result["cycles"],
            layout=(pins, set()),
            scratch_budget=scratch_size,
            seconds=seconds,
            independent_words={word for group in groups.values() for word in group.words()},
        )
    except ScratchPlacementError as exc:
        return {**result, "scratch_status": exc.status}, None
    result["forms"] = dict(Counter(form for _, form in plan))
    result["scratch"] = scratch
    return result, program


def main():
    import argparse

    from .literal_fragment import FULL, HALF, replay_case, sample, warm_memory, warm_word

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cases", type=int, default=4096)
    args = parser.parse_args()
    if args.cases < 1:
        parser.error("--cases must be positive")
    fragment, ports, scratch_size = warm_word()
    memory_spec = warm_memory(ports)
    for profile, caps in (("full", FULL), ("half", HALF)):
        for enabled in (False, True):
            result, program = compile_choices(
                fragment,
                ports,
                memory_spec,
                scratch_size,
                caps,
                boolean_inputs=frozenset(f"b{lane}" for lane in range(4)),
                allow_packet=enabled,
            )
            if program is None:
                raise RuntimeError(result)
            for seed in range(args.cases):
                entry, memory = sample("warm-word", fragment.inputs, seed)
                replay_case(fragment, program, ports, scratch_size, entry, memory, benchmark="warm-word", seed=seed)
            print(profile, "inferred" if enabled else "direct", result)


if __name__ == "__main__":
    main()
