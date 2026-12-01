"""Deterministic semantic-fragment lowering to the simulator's native ISA."""

from collections import Counter
from dataclasses import dataclass
from typing import Literal

from problem import SCRATCH_SIZE, SLOT_LIMITS, VLEN, Instruction

Word = str
Opcode = Literal["load", "packet", "xor", "and", "select", "constant", "offset", "add", "shl", "shr", "store"]
MASK = (1 << 32) - 1


@dataclass(frozen=True)
class Statement:
    opcode: Opcode
    outputs: tuple[Word, ...]
    inputs: tuple[Word, ...] = ()
    immediate: int = 0


@dataclass(frozen=True)
class Fragment:
    inputs: tuple[Word, ...]
    outputs: tuple[Word, ...]
    statements: tuple[Statement, ...]


def evaluate(
    fragment: Fragment, entry: dict[Word, int], memory: list[int]
) -> tuple[dict[Word, int], list[int]]:
    """Evaluate the declared transfer with sequential memory semantics."""
    values = {name: entry[name] for name in fragment.inputs}
    result = memory.copy()
    for operation in fragment.statements:
        operands = [values[name] for name in operation.inputs]
        match operation.opcode, operands:
            case "load", [address]:
                if not 0 <= address < len(result):
                    raise ValueError("load outside memory")
                words = [result[address]]
            case "packet", [address]:
                packet = result[address : address + VLEN]
                if address < 0 or len(packet) != VLEN:
                    raise ValueError("packet outside memory")
                words = packet[: len(operation.outputs)]
            case "xor", [left, right]:
                words = [left ^ right]
            case "and", [left, right]:
                words = [left & right]
            case "shl", [left, right]:
                words = [(left << right) & MASK]
            case "shr", [left, right]:
                words = [left >> right]
            case "select", [predicate, right, left]:
                words = [right if predicate else left]
            case "constant", []:
                words = [operation.immediate & MASK]
            case "offset", [address]:
                words = [(address + operation.immediate) & MASK]
            case "add", [left, right]:
                words = [(left + right) & MASK]
            case "store", [address, *payload]:
                if not 0 <= address <= len(result) - len(payload):
                    raise ValueError("store outside memory")
                result[address : address + len(payload)] = payload
                words = []
            case _:
                raise ValueError(f"unsupported operation: {operation}")
        values.update(zip(operation.outputs, words, strict=True))
    return {name: values[name] for name in fragment.outputs}, result


def compile_literal(
    fragment: Fragment,
    ports: dict[Word, int],
    scratch_size: int,
    capacities: dict[str, int],
) -> list[Instruction]:
    """Lower in declaration order with first-fit scratch and adjacent coissue."""
    if type(scratch_size) is not int or not 0 <= scratch_size <= SCRATCH_SIZE:
        raise ValueError("scratch size must be within machine bounds")
    if set(ports) != set(fragment.inputs + fragment.outputs):
        raise ValueError("a physical address is required for every port")
    if len(set(ports.values())) != len(ports) or any(
        type(address) is not int or not 0 <= address < scratch_size
        for address in ports.values()
    ):
        raise ValueError("port addresses must be distinct and in scratch")
    limits = {engine: limit for engine, limit in SLOT_LIMITS.items() if engine != "debug"}
    if capacities.keys() != limits.keys() or any(
        type(capacity) is not int or not 1 <= capacity <= limits[engine]
        for engine, capacity in capacities.items()
    ):
        raise ValueError("invalid engine capacities")

    remaining = Counter(fragment.outputs)
    remaining.update(name for op in fragment.statements for name in op.inputs)
    locations = {name: ports[name] for name in fragment.inputs if remaining[name]}
    defined = set(fragment.inputs)
    future_ports = {ports[name] for name in fragment.outputs if name not in defined}
    program: list[Instruction] = []
    bundle_reads: set[int] = set()
    bundle_writes: set[int] = set()
    bundle_store = False

    for op in fragment.statements:
        if len(set(op.outputs)) != len(op.outputs) or defined.intersection(op.outputs):
            raise ValueError(f"repeated definition: {op}")
        defined.update(op.outputs)
        sources = tuple(locations[name] for name in op.inputs)
        for name in op.inputs:
            remaining[name] -= 1
            if not remaining[name]:
                del locations[name]

        width = VLEN if op.opcode == "packet" else len(op.outputs)
        if op.opcode == "packet" and not 1 <= len(op.outputs) <= VLEN:
            raise ValueError(f"invalid packet result width: {op}")
        occupied = set(locations.values())
        if width:
            pinned = {ports[name] - off for off, name in enumerate(op.outputs) if name in ports}
            future_ports.difference_update(ports[name] for name in op.outputs if name in ports)
            live_offsets = [off for off, name in enumerate(op.outputs) if remaining[name]]
            candidates = sorted(pinned) if pinned else range(scratch_size - width + 1)
            start = next(
                (
                    base for base in candidates
                    if 0 <= base <= scratch_size - width
                    and occupied.isdisjoint(range(base, base + width))
                    and future_ports.isdisjoint(base + off for off in live_offsets)
                ),
                None,
            )
            if start is None or len(pinned) > 1:
                raise ValueError(f"no scratch span of {width} words for {op}")
            for off, name in enumerate(op.outputs):
                if remaining[name]:
                    locations[name] = start + off
            writes = set(range(start, start + width))
        else:
            start = 0
            writes = set()

        match op.opcode, len(op.outputs), sources:
            case "load", 1, (address,):
                engine, slot = "load", ("load", start, address)
            case "packet", _, (address,):
                engine, slot = "load", ("vload", start, address)
            case "xor", 1, (left, right):
                engine, slot = "alu", ("^", start, left, right)
            case "and", 1, (left, right):
                engine, slot = "alu", ("&", start, left, right)
            case "add", 1, (left, right):
                engine, slot = "alu", ("+", start, left, right)
            case "shl", 1, (left, right):
                engine, slot = "alu", ("<<", start, left, right)
            case "shr", 1, (left, right):
                engine, slot = "alu", (">>", start, left, right)
            case "select", 1, (predicate, right, left):
                engine, slot = "flow", ("select", start, predicate, right, left)
            case "constant", 1, ():
                engine, slot = "load", ("const", start, op.immediate)
            case "offset", 1, (address,):
                engine, slot = "flow", ("add_imm", start, address, op.immediate)
            case "store", 0, (address, source):
                engine, slot = "store", ("store", address, source)
            case "store", 0, (address, first, *tail) if tuple(tail) == tuple(
                range(first + 1, first + VLEN)
            ):
                engine, slot = "store", ("vstore", address, first)
            case _:
                raise ValueError(f"unsupported operation or store layout: {op}")

        reads = set(sources)
        if (
            not program
            or len(program[-1].get(engine, ())) == capacities[engine]
            or not reads.isdisjoint(bundle_writes)
            or not writes.isdisjoint(bundle_writes | bundle_reads)
            or bundle_store
            or engine == "store"
        ):
            program.append({})
            bundle_reads.clear()
            bundle_writes.clear()
        program[-1].setdefault(engine, []).append(slot)
        bundle_reads.update(reads)
        bundle_writes.update(writes)
        bundle_store = engine == "store"

    if any(name not in locations for name in fragment.outputs):
        raise ValueError("undefined output")
    return program
