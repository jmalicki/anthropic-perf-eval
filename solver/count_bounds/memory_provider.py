"""Register checked memory epochs in the joint Stage 1 provider cover.

A reference binds each physical source lane/address expression to a typed
precomputed operand. Its producer owns any address-selection or assembly
instructions. The registered provider counts the native contiguous memory
operations and carries the ordered route as its lowering recipe.
"""

import json
from collections import Counter
from dataclasses import dataclass
from hashlib import sha256

from .memory_effects import Check, Layout, Load, Loaded, Route, Store, verify
from .providers import Port, Provider, Work


@dataclass(frozen=True)
class Window:
    """Pinned owner epoch; outside accesses must follow its #141 contract."""

    name: str
    read_before: int
    cover_after: int
    layouts: tuple[Layout, ...]
    incoming: Port
    layout_proof: str

    def terminal(self, unit):
        # Geometry and observable final frame belong to the port's semantic
        # type. Incompatible discard permission cannot satisfy the same demand.
        geometry = [
            (
                p.name,
                p.size,
                sorted(p.bases.items()),
                sorted(p.owned),
                sorted(p.discard),
            )
            for p in self.layouts
        ]
        contract = [
            unit,
            self.read_before,
            self.cover_after,
            self.incoming.key,
            self.incoming.kind,
            sorted(geometry),
        ]
        digest = sha256(
            json.dumps(contract, separators=(",", ":")).encode()
        ).hexdigest()
        return Port(self.name + ".exit", "memory-state:" + digest)


@dataclass(frozen=True)
class Operand:
    port: Port
    lane: int = 0


@dataclass(frozen=True)
class NativeMemory:
    widths: tuple[int, ...]
    loads_per_packet: int
    stores_per_packet: int


@dataclass(frozen=True)
class Registration:
    check: Check
    provider: Provider | None
    recipe: Route | None
    native: tuple = ()
    result_events: tuple[tuple[Port, str], ...] = ()

    def output_registers(self, destinations):
        """Return verified typed result bindings from the physical load map."""
        if self.provider is None:
            raise ValueError("unverified route has no materialized outputs")
        return {port: destinations[event] for port, event in self.result_events}


def checked_provider(
    id,
    route,
    *,
    window,
    inputs,
    addresses,
    outputs,
    machine,
    setup=(),
    case_limit=4096,
    compositional=False,
):
    """Build one multi-output provider or return the failed/unknown check.

    Every emitted store/load address, including a literal address if the ISA
    needs a register, is an explicit operand requirement. The caller binds one
    port/lane per arbitrary input word. Distinct symbols may not accidentally
    refer to the same source lane. The terminal port is shared by alternatives
    with the same memory contract, so the cover cannot activate both.
    """
    if (
        not window.name
        or window.layout_proof != "L"
        or type(window.read_before) is not int
        or type(window.cover_after) is not int
        or not -1 <= window.read_before < window.cover_after
    ):
        raise ValueError("expected a named #141 pinned epoch and layout proof L")
    if (
        not machine.widths
        or any(type(w) is not int or w < 1 for w in machine.widths)
        or any(
            type(n) is not int or n < 1
            for n in (machine.loads_per_packet, machine.stores_per_packet)
        )
    ):
        raise ValueError("invalid native memory widths or issue limits")
    checker = verify
    if compositional:
        from .composed_memory import verify_composed

        checker = verify_composed
    check = checker(route, window.layouts, case_limit=case_limit)
    if check.status != "VERIFIED":
        return Registration(check, None, None)
    bundles = route.epoch.bundles
    # A materializable ordered recipe must release before the fixed cover.
    if max(0, window.read_before) + len(bundles) > window.cover_after:
        return Registration(
            Check("INVALID", check.cases, detail="recipe exceeds pinned owner epoch"),
            None,
            None,
        )
    counts = Counter()
    required_addresses = set()
    for bundle in bundles:
        issues = Counter()
        for event in bundle:
            engine = "load" if isinstance(event, Load) else "store"
            width = event.width if isinstance(event, Load) else len(event.words)
            if width not in machine.widths:
                return Registration(
                    Check(
                        "INVALID",
                        check.cases,
                        detail=f"unsupported native {engine} width {width}",
                    ),
                    None,
                    None,
                )
            required_addresses.add(event.address)
            issues[engine] += 1
        if (
            issues["load"] > machine.loads_per_packet
            or issues["store"] > machine.stores_per_packet
        ):
            return Registration(
                Check("INVALID", check.cases, detail="native memory issue overflow"),
                None,
                None,
            )
        counts.update(issues)
    if (
        set(inputs) != set(route.inputs)
        or set(addresses) != required_addresses
        or set(outputs) != set(route.observations)
    ):
        raise ValueError(
            "all source words, address expressions and observed outputs need exact bindings"
        )
    for operand in (*inputs.values(), *addresses.values()):
        if (
            not isinstance(operand, Operand)
            or not isinstance(operand.port, Port)
            or type(operand.lane) is not int
            or operand.lane < 0
        ):
            raise ValueError("expected a nonnegative lane of a typed operand")
    if len(set(inputs.values())) != len(inputs) or len(set(addresses.values())) != len(
        addresses
    ):
        raise ValueError(
            "distinct source words or address expressions alias the same bound lane"
        )
    for bundle in bundles:
        for event in bundle:
            if not isinstance(event, Store):
                continue
            fields = []
            for source in event.words:
                if isinstance(source, Loaded):
                    fields.append((("load", source.event), source.lane))
                elif isinstance(source, str) and source in inputs:
                    operand = inputs[source]
                    fields.append((("operand", operand.port), operand.lane))
                else:
                    return Registration(
                        Check(
                            "INVALID",
                            check.cases,
                            detail=f"{event.id} needs a precomputed data operand",
                        ),
                        None,
                        None,
                    )
            region, first = fields[0]
            if fields != [(region, first + i) for i in range(len(fields))]:
                return Registration(
                    Check(
                        "INVALID",
                        check.cases,
                        detail=f"{event.id} payload is not one contiguous native operand",
                    ),
                    None,
                    None,
                )
    if len(set(outputs.values())) != len(outputs):
        raise ValueError("distinct observed results need separate ports")
    required = {
        window.incoming,
        *(o.port for o in inputs.values()),
        *(o.port for o in addresses.values()),
    }
    produced = (*outputs.values(), window.terminal(route.unit))
    if required.intersection(produced) or len(set(produced)) != len(produced):
        raise ValueError("memory-state and value outputs must be fresh")
    provider = Provider(
        id, tuple(sorted(required)), tuple(produced), Work(**counts), tuple(setup)
    )
    # Retain the checked, immutable native recipe. Loaded references are
    # memory-SSA values, while Operand references name caller-owned live-ins.
    native = []
    for bundle in bundles:
        ops = []
        for event in bundle:
            ref = Loaded(event.id, 0)
            engine = "load"
            width = event.width if isinstance(event, Load) else len(event.words)
            if isinstance(event, Store):
                engine = "store"
                source = event.words[0]
                ref = inputs[source] if isinstance(source, str) else source
            ops.append((engine, width, addresses[event.address], ref))
        native.append(tuple(ops))
    return Registration(
        check,
        provider,
        route,
        tuple(native),
        tuple((port, event) for event, port in outputs.items()),
    )


def lower_frozen(registration, registers, destinations):
    """Emit the checked packets given a conservative disjoint scratch layout.

    registers maps external ports to physical bases; destinations maps each
    load event to fresh scratch. Under the proved address/value bindings the
    stream performs precisely the checked memory effects. Callers add pointer
    producers, set up live-ins and honor the pinned owner boundary separately.
    """
    from problem import SCRATCH_SIZE, SLOT_LIMITS, VLEN

    if (
        registration.provider is None
        or registration.check.status != "VERIFIED"
        or registration.recipe.unit != "word"
    ):
        raise ValueError(
            "only a verified word-addressed provider can lower to the frozen machine"
        )
    occupied = {}

    def bind(ref, width):
        mapping = registers if isinstance(ref, Operand) else destinations
        key = ref.port if isinstance(ref, Operand) else ref.event
        if key not in mapping or type(mapping[key]) is not int:
            raise ValueError(f"missing physical scratch base for {key}")
        addr = mapping[key] + ref.lane
        if addr < 0 or addr + width > SCRATCH_SIZE:
            raise ValueError("physical scratch range is out of bounds")
        for i in range(width):
            identity = (type(ref), key, ref.lane + i)
            if occupied.setdefault(addr + i, identity) != identity:
                raise ValueError("physical live-in/load-result overlap")
        return addr

    emitted = []
    for bundle in registration.native:
        packet = {}
        for engine, width, ptr, data in bundle:
            if width not in (1, VLEN):
                raise ValueError("unsupported frozen native width")
            op = ("v" if width == VLEN else "") + engine
            a = bind(ptr, 1)
            d = bind(data, width)
            slot = (op, d, a) if engine == "load" else (op, a, d)
            slots = packet.setdefault(engine, [])
            slots.append(slot)
            if len(slots) > SLOT_LIMITS[engine]:
                raise ValueError("frozen issue capacity exceeded")
        emitted.append(packet)
    return emitted
