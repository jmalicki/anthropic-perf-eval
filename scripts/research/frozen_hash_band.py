"""Compile canonical hash groups into the frozen public-880 issue calendar."""

import argparse
from collections import Counter, defaultdict
import json
from pathlib import Path
from random import Random

from ortools.sat.python import cp_model

from scripts.public_hash_trace import key, signatures
from scripts.public_kernel_archive import MANIFEST, canonical, sha256, verify_program
from scripts.research.frozen_packet_splice import _full_replay, slot_at
from scripts.research.frozen_region import FrozenRegion
from upstream.tests import frozen_problem as machine


W = machine.VLEN
MASK = (1 << 32) - 1


def spec(mode, association=0):
    """Fold affine stages, distribute the middle shift, and place tail encoding."""
    (a, c0, b, c, k0), (d, c1, e, f, k1), (g, c2, h, i, k2), (j, c3, k, l, k3), (m, c4, n, o, k4), (p, c5, q, r, k5) = (
        machine.HASH_STAGES
    )
    if (a, b, c, d, e, f, g, h, i, j, k, l, m, n, o, p, q, r) != (
        "+",
        "+",
        "<<",
        "^",
        "^",
        ">>",
        "+",
        "+",
        "<<",
        "+",
        "^",
        "<<",
        "+",
        "+",
        "<<",
        "^",
        "^",
        ">>",
    ):
        raise ValueError("unsupported HASH_STAGES grammar")
    middle_scale = 1 + (1 << k2)
    head_arms = (("a", "s"), ("a", c1), ("s", c1))
    arms = head_arms[association]
    remaining = next(arg for arg in ("a", "s", c1) if arg not in arms)
    nodes = {
        "a": ("multiply_add", "input", 1 + (1 << k0), c0),
        "s": (">>", "a", k1),
        "p": ("^", *arms),
        "b": ("^", "p", remaining),
        "l": ("multiply_add", "b", middle_scale, (c2 + c3) & MASK),
        "t": ("multiply_add", "b", (middle_scale << k3) & MASK, (c2 << k3) & MASK),
        "j": ("^", "l", "t"),
        "e": ("multiply_add", "j", 1 + (1 << k4), c4),
        "u": (">>", "e", k5),
    }
    if mode == "fused-child":
        if (c4 ^ c5) & 1:
            raise ValueError("masked true-parity fusion requires same odd constant parity")
        nodes["early"] = ("multiply_add", "j", 1 + (1 << k4) + (1 << k5), c4)
        nodes["mask"] = ("&", "early", 1 << k5)
        return nodes
    if mode.startswith("true-before"):
        nodes["repair"] = ("^", "e", c5)
        nodes["hash"] = ("^", "repair", "u")
    else:
        nodes["hash"] = ("^", "e", "u")
        if mode.startswith("true-after"):
            nodes["repair"] = ("^", "hash", c5)
    if not mode.endswith("-no-bit"):
        nodes["bit"] = ("&", "repair" if mode == "true-after" else "hash", 1)
    return nodes


def expr(op, *args):
    if op in ("^", "&"):
        return op, *sorted(args, key=repr)
    if op == "multiply_add":
        return op, *sorted(args[:2], key=repr), args[2]
    return op, *args


def formulas(nodes, x):
    terms = {"input": x}
    for name, (op, *args) in nodes.items():
        terms[name] = expr(op, *(terms[a] if isinstance(a, str) else a for a in args))
    return terms


HASH_LABELS = dict(
    zip(
        ("a", "s", "l", "t", "j", "e", "u"),
        ("head FMA", "head shift", "merged FMA 33", "merged FMA 16896", "merged XOR", "tail FMA", "tail shift"),
        strict=True,
    )
)
HEAD_LABELS = (
    {"p": "head XOR a with shift", "b": "head join after a^shift"},
    {"p": "head XOR C1 into a", "b": "head join after a^C1"},
    {"p": "head XOR C1 into shift", "b": "head join after shift^C1"},
)
HASH_TRACE_LABELS = {*HASH_LABELS.values(), *(label for head in HEAD_LABELS for label in head.values())}
TAIL_LABELS = {
    "lazy": {"hash": "tail lazy XOR", "bit": "branch lazy bit"},
    "lazy-no-bit": {"hash": "tail lazy XOR"},
    "true-after": {"hash": "tail lazy XOR", "repair": "tail restore lazy", "bit": "branch true bit"},
    "true-after-lazy-bit": {
        "hash": "tail lazy XOR",
        "repair": "tail restore lazy",
        "bit": "branch lazy bit",
    },
    "true-after-no-bit": {"hash": "tail lazy XOR", "repair": "tail restore lazy"},
    "true-before": {"repair": "tail C5 into e", "hash": "tail true from e^C5", "bit": "branch true bit"},
    "true-before-no-bit": {"repair": "tail C5 into e", "hash": "tail true from e^C5"},
    "fused-child": {"early": "early masked FMA", "mask": "early masked AND"},
}
INPUT_LABELS = ("node lazy and encoded", "node true and raw")


def trace_bands(tape, requests, seeds):
    """Identify candidate physical lane matches on independent full-machine traces."""
    labels = HASH_TRACE_LABELS | set(INPUT_LABELS)
    labels.update(label for tails in TAIL_LABELS.values() for label in tails.values())
    results = []
    for seed in seeds:
        rng = Random(f"hash band discovery {seed}")
        tree = machine.Tree(10, [rng.getrandbits(32) for _ in range(2047)])
        inputs = machine.Input([0] * 256, [rng.getrandbits(32) for _ in range(256)], 16)
        expected, output = signatures(tree, inputs)
        found = defaultdict(dict)

        class Probe(machine.Machine):
            def step(self, bundle, core):
                pc = core.pc - 1
                for engine in ("alu", "valu"):
                    for index, (op, dest, *args) in enumerate(bundle.get(engine, ())):
                        if op not in {"^", ">>", "&", "multiply_add"}:
                            continue
                        for offset in range(W if engine == "valu" else 1):
                            operands = (core.scratch[arg + offset] for arg in args)
                            for label, depth, item in expected.get(key(op, *operands), ()):
                                band = depth, item // W
                                if band not in requests or label not in labels:
                                    continue
                                k = band, label, item % W
                                # Track all matches; input-output equality alone cannot bind a port.
                                found[k][pc, engine, index] = dest + offset
                super().step(bundle, core)

        memory = machine.build_mem_image(tree, inputs)
        run = Probe(memory, tape, machine.DebugInfo({}))
        run.enable_pause = run.enable_debug = False
        run.run()
        if run.cycle != len(tape) or run.mem[memory[6] : memory[6] + 256] != output:
            raise ValueError("discovery program did not match frozen reference")
        results.append(found)

    return results


def discover(tape, requests, seeds=range(2), *, with_census=False):
    """Infer head association and tail shape before proving physical dataflow."""
    traces = trace_bands(tape, requests, seeds)
    groups, modes, donor_associations, incoming = {}, {}, {}, {}
    for band in sorted(requests):

        def lane_matches(label):
            return [set.intersection(*(set(trace[band, label, lane].items()) for trace in traces)) for lane in range(W)]

        matching = {label: lane_matches(label) for label in INPUT_LABELS}
        incoming[band] = {label: sum(len(matches) == 1 for matches in lanes) for label, lanes in matching.items()}
        matched = {}
        for label in {*HASH_TRACE_LABELS, *(label for tails in TAIL_LABELS.values() for label in tails.values())}:
            lanes = lane_matches(label)
            if all(len(matches) == 1 for matches in lanes):
                matched[label] = tuple(matches.pop() for matches in lanes)
        shapes = [(mode, tails) for mode, tails in TAIL_LABELS.items() if set(tails.values()) <= matched.keys()]
        heads = [association for association, head in enumerate(HEAD_LABELS) if set(head.values()) <= matched.keys()]
        if len(heads) != 1 or not shapes or not set(HASH_LABELS.values()) <= matched.keys():
            raise ValueError(f"{band}: no complete observed hash shape, {sorted(matched)}")
        # Prefer the fullest matching formula. The structural walk validates its
        # actual inputs and rejects any missing or incompatible tail edge.
        mode, tails = max(shapes, key=lambda row: len(row[1]))
        (association,) = heads
        labels = HASH_LABELS | HEAD_LABELS[association] | tails
        groups[band] = {node: matched[labels[node]] for node in spec(mode, association)}
        donor_associations[band] = association
        modes[band] = mode
    bindings = groups, modes, donor_associations
    return (*bindings, incoming) if with_census else bindings


def constant_reader(tape, index):
    """Resolve arithmetic-only constant setup and the validated frozen7 header."""
    from functools import cache

    header = (16, 2047, 256, 10, 7, 2054, 2310)
    if (
        tuple(machine.build_mem_image(machine.Tree(10, [0] * 2047), machine.Input([0] * 256, [0] * 256, 16))[:7])
        != header
    ):
        raise ValueError("unexpected frozen7 header")

    @cache
    def value(word, writer):
        if writer is None:
            return 0
        op, *args = slot_at(tape, writer)
        pc, engine, _ = writer

        def read(address):
            return value(address, index.source(address, pc))

        if engine == "load" and op == "const":
            return args[1]
        if engine == "load" and op == "vload" and index.store_epochs[pc] == 0:
            base = read(args[1])
            if base is not None and 0 <= base + word - args[0] < len(header):
                return header[base + word - args[0]]
        if engine == "flow" and op == "add_imm":
            source = read(args[1])
            return None if source is None else (source + args[2]) & MASK
        if engine == "flow" and op in {"select", "vselect"}:
            dst, predicate, yes, no = args
            lane = word - dst
            bit = read(predicate + lane)
            return None if bit is None else read((yes if bit else no) + lane)
        if engine == "valu" and op == "vbroadcast":
            return read(args[1])
        if engine in {"alu", "valu"}:
            if op in {"==", "^", "-"} and args[1] == args[2]:
                return int(op == "==")
            if op in {"^", "&", "|", ">>", "<<", "*", "+", "-", "multiply_add"}:
                source = [read(arg + word - args[0]) for arg in args[1:]]
                if all(item is not None for item in source):
                    return scalar_eval(op, source)
        return None

    return value


def operand_versions(tape, index, ref, word):
    _, dest, *args = slot_at(tape, ref)
    return tuple((arg + word - dest, index.source(arg + word - dest, ref[0])) for arg in args)


def bind(tape, groups, modes, donor_associations):
    owners = {
        (word, ref): (band, node, lane)
        for band, group in groups.items()
        for node, lanes in group.items()
        for lane, (ref, word) in enumerate(lanes)
    }
    refs = {ref for _, ref in owners}
    index = FrozenRegion(tape, refs, start=min(ref[0] for ref in refs), stop=max(ref[0] for ref in refs) + 1)
    if set(owners) != {(word, ref) for ref in refs for word in index.effects[ref][0]}:
        raise ValueError("a selected physical instruction has unclassified lanes")
    inputs = {}
    constants = defaultdict(set)
    const_value = constant_reader(tape, index)
    for band, group in groups.items():
        for lane in range(W):
            ref, word = group["a"][lane]
            operands = operand_versions(tape, index, ref, word)
            (x,) = (v for v in operands[:2] if const_value(*v) is None)
            inputs[band, lane] = x
            expected = formulas(spec(modes[band], donor_associations[band]), ("input", lane))
            seen = {x: expected["input"]}
            for node, versions in group.items():
                ref, word = versions[lane]
                operands = operand_versions(tape, index, ref, word)
                terms = []
                for version in operands:
                    if version in seen:
                        terms.append(seen[version])
                    else:
                        value = const_value(*version)
                        if value is None:
                            raise ValueError(f"untyped input {version} at {band}/{node}/{lane}")
                        terms.append(value)
                        constants[value].add(version)
                actual = expr(slot_at(tape, ref)[0], *terms)
                if actual != expected[node]:
                    raise ValueError(f"canonical dependency proof failed at {band}/{node}/{lane}")
                seen[word, ref] = actual
    return index, owners, inputs, constants


def bind_prehash_packet(tape, index, owners, inputs, bands):
    """Absorb the root XOR when its input is an exact version of VLOAD word 2."""
    packet_ports = {}
    for band in sorted(bands):
        candidates = []
        for lane in range(W):
            word, ref = inputs[band, lane]
            if ref is None or ref[1] != "alu" or slot_at(tape, ref)[0] != "^":
                raise ValueError(f"{band}/{lane}: prehash was not a scalar packet XOR")
            operands = operand_versions(tape, index, ref, word)
            roots = [version for version in operands if packet_payload(tape, index, version)]
            if len(roots) != 1:
                raise ValueError(f"{band}/{lane}: prehash needs exactly one packet payload operand")
            (root,) = roots
            (state,) = (candidate for candidate in operands if candidate != root)
            candidates.append((state, root))
            owners[word, ref] = band, "prehash", lane
        packet_ports[band] = tuple(candidates)
    refs = {ref for _, ref in owners}
    index = index.with_selection(refs, start=min(ref[0] for ref in refs), stop=max(ref[0] for ref in refs) + 1)
    links = {}
    for band, lanes in packet_ports.items():
        for offset, role in enumerate(("state", "root")):
            sources = [owners.get(pair[offset]) for pair in lanes]
            if any(sources):
                source_band, node, _ = next(source for source in sources if source is not None)
                if sources != [(source_band, node, lane) for lane in range(W)]:
                    raise ValueError(f"{band}/{role}: mixed selected and retained incoming versions")
                links[band, role] = source_band, node
    for port in index.live_outs():
        band, node, lane = owners[port.word, port.producer]
        if node == "prehash":
            raise ValueError(f"{band}/{lane}: prehash word {port.word} has exterior readers {port.readers}")
    return index, packet_ports, links


def packet_payload(tape, index, version):
    word, ref = version
    if ref is None:
        return False
    op, dst, *args = slot_at(tape, ref)
    if ref[1] == "load":
        return op == "vload" and word == dst + 2
    if (ref[1], op) not in {("flow", "select"), ("flow", "vselect")}:
        return False
    lane = word - dst
    _, yes, no = (arg + lane for arg in args)
    load = index.source(no, ref[0])
    if load is None or load[1] != "load" or index.source(yes, ref[0]) != load:
        return False
    kind, base, *_ = slot_at(tape, load)
    return kind == "vload" and {yes, no} == {base, base + 1}


def add_packet_prehash(graph):
    return {
        "prehash": ("^", "state", "root"),
        **{name: (op, *("prehash" if arg == "input" else arg for arg in args)) for name, (op, *args) in graph.items()},
    }


def scalar_eval(op, args):
    if op == "multiply_add":
        return (args[0] * args[1] + args[2]) & MASK
    a, b = args
    if op == ">>":
        return a >> b
    if op == "<<":
        return (a << b) & MASK
    return {"^": a ^ b, "&": a & b, "|": a | b, "+": (a + b) & MASK, "-": (a - b) & MASK, "*": (a * b) & MASK}[op]


def version_window(index, word, producer):
    birth = 0 if producer is None else producer[0] + 1
    end = next(
        (ref[0] for ref in index.writers[word] if ref not in index.selected and ref[0] >= birth), index.window.stop - 1
    )
    return birth, end


def fixed_reservations(index, live):
    """Subtract the lifetimes of every exterior version and every exterior write."""
    start, stop = index.window.start, index.window.stop
    for word in range(machine.SCRATCH_SIZE):
        held = set()
        for producer in (None, *index.writers[word]):
            if producer in index.selected:
                continue
            reads = [ref[0] for ref in index.versions.get((word, producer), ()) if ref not in index.selected]
            lease = live.get((word, producer))
            if lease is not None:
                reads.append(lease)
            if producer is None and not reads:
                continue
            # Before boundary 0 the initial zero version exists without a write.
            birth = 0 if producer is None else 2 * producer[0] + 1
            death = max(birth + 1, 2 * max(reads, default=-1) + 1)
            held.update(range(max(birth, 2 * start), min(death, 2 * stop)))
        for point in sorted(held):
            yield word, point


def entry_versions(inputs, packet_ports=None, links=None):
    ports = defaultdict(dict)
    for (band, lane), version in inputs.items():
        if not packet_ports or band not in packet_ports:
            ports[band, "input"][lane] = version
    for band, lanes in (packet_ports or {}).items():
        for lane, (state, root) in enumerate(lanes):
            ports[band, "state"][lane] = state
            ports[band, "root"][lane] = root
    return {id: tuple(items[lane] for lane in range(W)) for id, items in ports.items() if id not in (links or {})}


def _changes_exported_head(index, owners, specs, donor_associations):
    for port in index.live_outs():
        band, node, _ = owners[port.word, port.producer]
        if node == "p" and specs[band][node] != spec("lazy", donor_associations[band])[node]:
            return True
    return False


def _geometry(
    index,
    owners,
    inputs,
    constants,
    groups,
    specs,
    association,
    seconds,
    *,
    donor_associations,
    split_scalar=False,
    unaligned=False,
    packet_ports=None,
    links=None,
):
    if _changes_exported_head(index, owners, specs, donor_associations):
        return {"status": "BLOCKED_INTERMEDIATE_ASSOCIATION"}, None
    model = cp_model.CpModel()
    lo, hi = index.window.start, index.window.stop - 1
    ports = {(port.word, port.producer): port for port in index.live_outs()}
    outputs = defaultdict(list)
    for version, port in ports.items():
        band, node, lane = owners[version]
        outputs[band, node].append((lane, port))

    # Constants stay fixed through each candidate version's available interval.
    # The solver bounds the separate prehash input lifetimes by actual use.
    versions = {v for choices in constants.values() for v in choices}
    reserves = {version: version_window(index, *version)[1] for version in versions}
    busy = defaultdict(set)
    for word, point in fixed_reservations(index, reserves):
        busy[point].add(word)

    external = {}
    links = links or {}
    entries = entry_versions(inputs, packet_ports, links)
    entry_words, entry_windows = {}, {}
    for (band, role), versions in entries.items():
        words = [word for word, _ in versions]
        if role == "input" and words != list(range(words[0], words[0] + W)):
            return {"status": "BLOCKED_STRIDED_INPUT"}, None
        entry_words[band, role] = words
        entry_windows[band, role] = [version_window(index, *version) for version in versions]
    for constant, candidates in constants.items():
        by_word = defaultdict(list)
        for word, producer in candidates:
            by_word[word].append(producer)
        vectors = []
        for base in by_word:
            if all(base + lane in by_word for lane in range(W)):
                windows = [
                    [version_window(index, base + lane, producer) for producer in by_word[base + lane]]
                    for lane in range(W)
                ]
                allowed = [
                    tick for tick in range(lo, hi + 1) if all(any(a <= tick <= b for a, b in lane) for lane in windows)
                ]
                if allowed:
                    vectors.append((base, tuple(allowed)))
        if not vectors:
            return {"status": "BLOCKED_CONSTANT_VECTOR", "constant": constant}, None
        external[constant] = sorted(vectors)

    times, lane_times, bases, use_vector = {}, {}, {}, {}
    positions, lifetimes = [], []
    ends = {}
    op_intervals = defaultdict(list)
    requirements = defaultdict(list)
    pin_bases = {port.word - lane for pins in outputs.values() for lane, port in pins}
    pool = set(range(0, machine.SCRATCH_SIZE - W + 1, 1 if unaligned else W))
    sentinel = 2 * hi + 2
    footprint_table = {}
    for base in sorted(pool | pin_bases):
        if not 0 <= base <= machine.SCRATCH_SIZE - W:
            continue
        footprint = set(range(base, base + W))
        next_conflict = sentinel
        table = {}
        for point in reversed(range(2 * lo + 1, sentinel)):
            if busy[point] & footprint:
                next_conflict = point
            if point % 2 and next_conflict > point:
                table[point // 2] = next_conflict
        footprint_table[base] = table

    for band in groups:
        graph = specs[band]
        upper = {name: hi for name in graph}
        for name, (_, *args) in reversed(graph.items()):
            pins = outputs[band, name]
            if len(pins) == W:
                upper[name] = min(upper[name], max(port.last_issue for _, port in pins))
            for arg in args:
                if arg in graph:
                    upper[arg] = min(upper[arg], upper[name] - 1)
        lower = {
            role: min(first for first, _ in windows) - 1
            for (owner, role), windows in entry_windows.items()
            if owner == band
        }
        lower.update({role: lo - 1 for owner, role in links if owner == band})
        for name, (op, *args) in graph.items():
            lower[name] = max(lo, max(lower[arg] + 1 for arg in args if isinstance(arg, str)))
            earliest, latest = lower[name], upper[name]
            if earliest > latest:
                return {
                    "status": "INFEASIBLE_BOUNDARY_WINDOW",
                    "band": band,
                    "tap": name,
                    "interval": [earliest, latest],
                }, None
            id = band, name
            label = f"{band}/{name}"
            time = times[id] = model.new_int_var(earliest, latest, f"{label}/issue")
            if (split_scalar or name == "prehash") and op != "multiply_add":
                ticks = tuple(model.new_int_var(earliest, latest, f"{label}/issue/{lane}") for lane in range(W))
                model.add_min_equality(time, ticks)
            else:
                ticks = (time,) * W
            lane_times[id] = ticks
            base = bases[id] = model.new_int_var(0, machine.SCRATCH_SIZE - W, f"{label}/base")
            pins = outputs[id]
            permitted = sorted(pool) if not pins else sorted({port.word - lane for lane, port in pins})
            if pins and len(permitted) != 1:
                return {"status": "BLOCKED_NONCONTIGUOUS_EXPORT", "band": band, "tap": name}, None
            for lane, port in pins:
                model.add_linear_constraint(ticks[lane], port.first_issue, port.last_issue)
            pinned = dict(pins)
            if not pins:
                end = add_lifetime(model, base, W, time, hi, lo, label, positions, lifetimes)
                for tick in set(ticks):
                    model.add(end >= 2 * tick + 2)
                ends[id] = (end,) * W
                triples = [
                    (candidate, tick, first)
                    for candidate in permitted
                    for tick, first in footprint_table.get(candidate, {}).items()
                    if earliest <= tick <= latest
                ]
                if not triples:
                    return {"status": "BLOCKED_SCRATCH_FOOTPRINT", "band": band, "tap": name}, None
                ceiling = model.new_int_var(2 * lo + 2, sentinel, f"{label}/ceiling")
                model.add_allowed_assignments([base, time, ceiling], triples)
                model.add(end <= ceiling).only_enforce_if(_inside_conflict(model, ceiling, sentinel, label))
            else:
                # Consumers can release an individual tap lane even when another
                # lane of the same vector remains live.
                model.add(base == permitted[0])
                lane_ends = []
                for lane, tick in enumerate(ticks):
                    word = permitted[0] + lane
                    port = pinned.get(lane)
                    until = max((ref[0] for ref in port.readers), default=hi) if port else hi
                    end = add_lifetime(
                        model, base + lane, 1, tick, max(hi, until), lo, f"{label}/{lane}", positions, lifetimes
                    )
                    if port:
                        model.add(end >= 2 * until + 1)
                    options = []
                    for issue in range(earliest, latest + 1):
                        first = next(
                            (point for point in range(2 * issue + 1, sentinel) if word in busy[point]), sentinel
                        )
                        if first > 2 * issue + 1:
                            options.append((issue, first))
                    if not options:
                        return {"status": "BLOCKED_TAP_LANE", "band": band, "tap": name, "lane": lane}, None
                    ceiling = model.new_int_var(2 * lo + 2, sentinel, f"{label}/{lane}/ceiling")
                    model.add_allowed_assignments([tick, ceiling], options)
                    model.add(end <= ceiling).only_enforce_if(
                        _inside_conflict(model, ceiling, sentinel, f"{label}/{lane}")
                    )
                    lane_ends.append(end)
                ends[id] = tuple(lane_ends)

            vector = use_vector[id] = model.new_bool_var(f"{label}/vector")
            if op == "multiply_add":
                model.add(vector == 1)
            elif name == "prehash":
                model.add(vector == 0)
            op_intervals["valu"].append((model.new_optional_fixed_size_interval_var(time, 1, vector, label), 1))
            if ticks[0] is time:
                op_intervals["alu"].append(
                    (model.new_optional_fixed_size_interval_var(time, 1, vector.Not(), label), W)
                )
            else:
                for tick in ticks:
                    model.add(tick == time).only_enforce_if(vector)
                    op_intervals["alu"].append(
                        (model.new_optional_fixed_size_interval_var(tick, 1, vector.Not(), label), 1)
                    )
            for arg in args:
                requirements[id].append(arg)

    constant_bases = {}
    entry_reads = defaultdict(list)
    for id, args in requirements.items():
        band, _ = id
        for arg in args:
            if (band, arg) in entries:
                windows = entry_windows[band, arg]
                for tick, (first, last), version in zip(lane_times[id], windows, entries[band, arg], strict=True):
                    model.add_linear_constraint(tick, first, last)
                    entry_reads[version].append(tick)
            elif isinstance(arg, str):
                source = links.get((band, arg), (band, arg))
                for tick, source_tick, end in set(
                    zip(
                        lane_times[id],
                        lane_times[source],
                        ends[source],
                        strict=True,
                    )
                ):
                    model.add(tick >= source_tick + 1)
                    model.add(end >= 2 * tick + 1)
            elif arg in external:
                options = external[arg]
                constant_base = model.new_int_var_from_domain(
                    cp_model.Domain.from_values([base for base, _ in options]), f"{id}/{arg}/constant"
                )
                constant_bases[id, arg] = constant_base
                permitted = [(base, t) for base, ticks in options for t in ticks]
                for tick in set(lane_times[id]):
                    model.add_allowed_assignments([constant_base, tick], permitted)
            else:
                return {"status": "BLOCKED_MISSING_CONSTANT", "constant": arg}, None
    for (word, writer), ticks in entry_reads.items():
        start = max(2 * lo, 0 if writer is None else 2 * writer[0] + 1)
        end = model.new_int_var(start, sentinel, f"input/{word}/{writer}/end")
        model.add_max_equality(end, [2 * tick + 1 for tick in ticks])
        life = model.new_int_var(0, sentinel - start, f"input/{word}/{writer}/life")
        positions.append(model.new_fixed_size_interval_var(word, 1, f"entry/{word}"))
        lifetimes.append(model.new_interval_var(start, life, end, f"entry/{word}"))
    model.add_no_overlap_2d(positions, lifetimes)
    for engine, entries in op_intervals.items():
        capacity = machine.SLOT_LIMITS[engine]
        for tick in range(lo, hi + 1):
            outside = index.window.outside[tick - lo].get(engine, 0)
            if outside:
                entries.append((model.new_fixed_size_interval_var(tick, 1, f"outside/{tick}"), outside))
        intervals, demands = zip(*entries)
        model.add_cumulative(intervals, demands, capacity)
    model.maximize(sum(use_vector.values()))
    solver = cp_model.CpSolver()
    solver.parameters.num_search_workers = 1
    solver.parameters.max_time_in_seconds = seconds
    if error := model.validate():
        raise ValueError(error)
    status = solver.solve(model)
    report = {
        "status": solver.status_name(status),
        "temps_base_choices": len(pool),
        "association": association,
        "seconds": solver.wall_time,
    }
    if status not in {cp_model.FEASIBLE, cp_model.OPTIMAL}:
        return report, None
    plan = []
    for id, time in times.items():
        band, name = id
        op, *args = specs[band][name]
        dest = solver.value(bases[id])

        def operand_words(arg):
            if (band, arg) in entry_words:
                return entry_words[band, arg]
            source = links.get((band, arg), (band, arg))
            base = solver.value(bases[source] if isinstance(arg, str) else constant_bases[id, arg])
            return tuple(range(base, base + W))

        operands = [operand_words(arg) for arg in args]
        if solver.boolean_value(use_vector[id]):
            plan.append((solver.value(time), "valu", (op, dest, *(a[0] for a in operands)), id, 0))
        else:
            for lane in range(W):
                plan.append(
                    (
                        solver.value(lane_times[id][lane]),
                        "alu",
                        (op, dest + lane, *(a[lane] for a in operands)),
                        id,
                        lane,
                    )
                )
    report["vector_objective"] = [solver.objective_value, solver.best_objective_bound]
    return report, plan


def add_lifetime(model, base, width, tick, last, lo, label, positions, lifetimes):
    end_max = 2 * last + 2
    end = model.new_int_var(2 * lo + 2, end_max, f"{label}/end")
    duration = model.new_int_var(1, end_max - 2 * lo, f"{label}/life")
    positions.append(model.new_fixed_size_interval_var(base, width, label))
    lifetimes.append(model.new_interval_var(2 * tick + 1, duration, end, label))
    return end


def _inside_conflict(model, ceiling, sentinel, label):
    conflict = model.new_bool_var(f"{label}/outside-conflict")
    model.add(ceiling < sentinel).only_enforce_if(conflict)
    model.add(ceiling == sentinel).only_enforce_if(conflict.Not())
    return conflict


def install(tape, index, owners, inputs, specs, plan, *, donor_associations, packet_ports=None, links=None):
    """Verify actual encoding, full-width producer identities and untouched exterior."""
    if _changes_exported_head(index, owners, specs, donor_associations):
        raise ValueError("alternate association cannot replace an exported p")
    emitted = defaultdict(list)
    for item in plan:
        pc, engine, slot, id, lane = item
        if not index.window.start <= pc < index.window.stop or engine not in {"alu", "valu"}:
            raise ValueError("generated slot outside the arithmetic region")
        if slot[0] == "multiply_add" and engine != "valu":
            raise ValueError("multiply_add requires the vector engine")
        emitted[pc, engine].append((slot, id, lane))

    splice, retained, generated = [], {}, {}
    for pc, bundle in enumerate(tape):
        repl = {}
        for engine in machine.SLOT_LIMITS:
            slots = []
            for offset, slot in enumerate(bundle.get(engine, ())):
                ref = pc, engine, offset
                if ref not in index.selected:
                    retained[pc, engine, len(slots)] = ref
                    slots.append(slot)
            for slot, id, lane in emitted[pc, engine]:
                generated[pc, engine, len(slots)] = id, lane
                slots.append(list(slot))
            if len(slots) > machine.SLOT_LIMITS[engine]:
                raise ValueError(f"capacity exceeded at {pc}/{engine}")
            if slots:
                repl[engine] = slots
        splice.append(repl)

    final = FrozenRegion(splice, (), start=index.window.start, stop=index.window.stop)
    tags = {}
    links = links or {}
    entries = entry_versions(inputs, packet_ports, links)
    const_value = constant_reader(tape, index)
    kept_reads = 0
    for ref, (_, reads) in final.effects.items():
        if any(not 0 <= w < machine.SCRATCH_SIZE for w in reads | final.effects[ref][0]):
            raise ValueError(f"out-of-range scratch operand in {ref}")
        if ref in retained:
            old = retained[ref]
            for word in reads:
                before, after = index.source(word, old[0]), final.source(word, ref[0])
                if before in index.selected:
                    if tags.get((word, after)) != owners[word, before]:
                        raise ValueError(f"typed outside observation drift at {ref}, word {word}")
                elif before != retained.get(after) or (after is not None and after not in retained):
                    raise ValueError(f"outside reaching-version drift at {ref}, word {word}")
                kept_reads += 1
            continue
        (band, name), start_lane = generated[ref]
        op, dest, *args = slot_at(splice, ref)
        want_op, *want_args = specs[band][name]
        if op != want_op or len(args) != len(want_args):
            raise ValueError(f"generated opcode drift at {ref}")
        for offset in range(W if ref[1] == "valu" else 1):
            lane = start_lane + offset
            for arg, want in zip(args, want_args, strict=True):
                word = arg + offset
                writer = final.source(word, ref[0])
                if (band, want) in entries:
                    actual = (word, retained.get(writer))
                    if actual != entries[band, want][lane] or writer in generated:
                        raise ValueError(f"generated prehash port drift at {ref}/{lane}")
                elif isinstance(want, str):
                    if tags.get((word, writer)) != (*links.get((band, want), (band, want)), lane):
                        raise ValueError(f"generated dependency drift at {ref}/{lane}")
                elif writer in generated or const_value(word, retained.get(writer)) != want:
                    raise ValueError(f"generated constant drift at {ref}/{lane}")
            tags[dest + offset, ref] = (band, name, lane)
    actual = Counter(tags.values())
    expected = {(band, node, lane) for band, _, lane in owners.values() for node in specs[band]}
    if set(actual) != expected or set(actual.values()) != {1}:
        raise ValueError("generated node lane coverage differs from the hash spec")
    return splice, {
        "outside_scratch_reads": kept_reads,
        "proved_generated_words": len(tags),
        "scratch_high_water": 1 + max(word for word, _ in tags),
    }


def study(tape, bands, seconds, cases, *, split_scalar=False, unaligned=False, coupled=()):
    groups, modes, donor_associations = discover(tape, bands)
    index, owners, inputs, constants = bind(tape, groups, modes, donor_associations)
    if not set(coupled) <= bands:
        raise ValueError("coupled packet bands must be selected hash bands")
    packet_ports, links = {}, {}
    if coupled:
        index, packet_ports, links = bind_prehash_packet(tape, index, owners, inputs, coupled)
    trials, candidates = [], []
    for a in range(3):
        specs = {band: spec(modes[band], a) for band in groups}
        for band in coupled:
            specs[band] = add_packet_prehash(specs[band])
        result, plan = _geometry(
            index,
            owners,
            inputs,
            constants,
            groups,
            specs,
            a,
            seconds,
            donor_associations=donor_associations,
            split_scalar=split_scalar,
            unaligned=unaligned,
            packet_ports=packet_ports,
            links=links,
        )
        trials.append(result)
        if plan is not None:
            candidates.append((len(plan), a, specs, plan))
    report = {
        "bands": [{"depth": d, "group": g, "tail": modes[d, g]} for d, g in groups],
        "anchors": [index.window.start, index.window.stop],
        "split_scalar": split_scalar,
        "unaligned_temporaries": unaligned,
        "trials": trials,
        "inputs": [
            {
                "band": band,
                "lane": lane,
                "word": word,
                "producer": source,
                "issue_window": version_window(index, word, source),
            }
            for (band, lane), (word, source) in inputs.items()
        ],
        "outside_taps": [
            {
                "tag": owners[port.word, port.producer],
                "word": port.word,
                "producer": port.producer,
                "readers": port.readers,
                "issue_window": [port.first_issue, port.last_issue],
            }
            for port in index.live_outs()
        ],
        "removed": dict(Counter(ref[1] for ref in index.refs)),
    }
    if not candidates:
        return report, None
    _, a, specs, plan = min(candidates)
    splice, proof = install(
        tape,
        index,
        owners,
        inputs,
        specs,
        plan,
        donor_associations=donor_associations,
        packet_ports=packet_ports,
        links=links,
    )
    generated = Counter(engine for _, engine, *_ in plan)
    generated_words = {
        (band, node, lane + offset): (slot[1] + offset, tick)
        for tick, engine, slot, (band, node), lane in plan
        for offset in range(W if engine == "valu" else 1)
    }
    exterior = {(port.word, port.producer) for port in index.live_outs()}
    old_encoding = Counter((ref[1], tuple(slot_at(tape, ref))) for ref in index.refs)
    new_encoding = Counter((engine, ins) for _, engine, ins, *_ in plan)
    old_site = Counter((ref[0], ref[1], tuple(slot_at(tape, ref))) for ref in index.refs)
    new_site = Counter((tick, engine, ins) for tick, engine, ins, *_ in plan)
    donor_ticks = {(band, node, lane): ref[0] for (word, ref), (band, node, lane) in owners.items()}
    moved_lane_ops = sum(
        tick != donor_ticks[(band, node, lane + offset)]
        for tick, engine, _, (band, node), lane in plan
        for offset in range(W if engine == "valu" else 1)
    )
    report.update(
        {
            "association": a,
            "emitted": dict(generated),
            "parent_sha256": sha256(canonical(tape)),
            "program_sha256": sha256(canonical(splice)),
            "coupled_bands": sorted(coupled),
            "plan": [
                {"tick": tick, "engine": engine, "slot": slot, "band": band, "node": node, "start_lane": lane}
                for tick, engine, slot, (band, node), lane in plan
            ],
            "generated_cross_band_inputs": [
                {
                    "consumer": band,
                    "role": role,
                    "producer": source,
                    "node": node,
                    "lanes": [
                        {
                            "old_word": version[0],
                            "new_word": generated_words[source, node, lane][0],
                            "has_exterior_reader": version in exterior,
                        }
                        for lane, version in enumerate(
                            pair[("state", "root").index(role)] for pair in packet_ports[band]
                        )
                    ],
                }
                for (band, role), (source, node) in links.items()
            ],
            "solver_owned_prehash": [
                {
                    "band": band,
                    "lane": lane,
                    "old_word": inputs[band, lane][0],
                    "new_word": slot[1],
                    "issue": tick,
                    "old_issue": inputs[band, lane][1][0],
                }
                for tick, _, slot, (band, name), lane in plan
                if name == "prehash"
            ],
            "emitted_slots_with_new_encoding": (new_encoding - old_encoding).total(),
            "emitted_slots_with_new_encoding_or_issue": (new_site - old_site).total(),
            "moved_lane_issue_cycles": moved_lane_ops,
            "proof": proof,
            "replay": _full_replay(tape, splice, cases),
        }
    )
    return report, splice


def verify_recorded_plan(tape, report, *, include_replaced_slots=False):
    """Reconstruct and prove a recorded splice without re-solving its calendar."""
    if report["parent_sha256"] != sha256(canonical(tape)):
        raise ValueError("hash plan parent tape digest differs")
    expected_modes = {(row["depth"], row["group"]): row["tail"] for row in report["bands"]}
    groups, modes, donor_associations = discover(tape, set(expected_modes))
    if modes != expected_modes:
        raise ValueError("hash plan tail modes differ from the parent")
    index, owners, inputs, _ = bind(tape, groups, modes, donor_associations)
    coupled = [tuple(pair) for pair in report["coupled_bands"]]
    packet_ports, links = {}, {}
    if coupled:
        index, packet_ports, links = bind_prehash_packet(tape, index, owners, inputs, coupled)
    specs = {band: spec(mode, report["association"]) for band, mode in modes.items()}
    for band in coupled:
        specs[band] = add_packet_prehash(specs[band])
    plan = [
        (row["tick"], row["engine"], tuple(row["slot"]), (tuple(row["band"]), row["node"]), row["start_lane"])
        for row in report["plan"]
    ]
    output, proof = install(
        tape,
        index,
        owners,
        inputs,
        specs,
        plan,
        donor_associations=donor_associations,
        packet_ports=packet_ports,
        links=links,
    )
    if report["program_sha256"] != sha256(canonical(output)):
        raise ValueError("hash plan result tape digest differs")
    if include_replaced_slots:
        return output, proof, index.refs
    return output, proof


def census(tape):
    """Inventory typed, full-width hashes and actual live boundary ports."""
    requested = {(depth, group) for depth in range(16) for group in range(256 // W)}
    groups, modes, donor_associations, incoming = discover(tape, requested, with_census=True)
    index, owners, inputs, _ = bind(tape, groups, modes, donor_associations)
    rows = []
    for band, group in groups.items():
        taps = Counter()
        anchors = {ref for lanes in group.values() for ref, _ in lanes}
        for node, lanes in group.items():
            for ref, word in lanes:
                if any(reader not in anchors for reader in index.versions[word, ref]):
                    taps[node] += 1
        prehash = [inputs[band, lane] for lane in range(W)]
        issue = Counter(ref[1] for ref in anchors)
        input_words = [word for word, _ in prehash]
        packet_xor, free_prehash = 0, 0
        outside_prehash = []
        for word, ref in prehash:
            if ref is None or ref[1] != "alu" or slot_at(tape, ref)[0] != "^":
                continue
            operands = operand_versions(tape, index, ref, word)
            if sum(packet_payload(tape, index, candidate) for candidate in operands) != 1:
                continue
            packet_xor += 1
            readers = [reader for reader in index.versions[word, ref] if reader not in anchors]
            free_prehash += not readers
            if readers:
                outside_prehash.append({"word": word, "producer": ref, "readers": readers})
        rows.append(
            {
                "band": band,
                "tail": modes[band],
                "donor_association": donor_associations[band],
                "live_taps": dict(taps),
                "input_anchor": [min(ref[0] for ref in anchors), max(ref[0] for ref in anchors) + 1],
                "input_contiguous": input_words == list(range(input_words[0], input_words[0] + W)),
                "prehash_trace_matches": incoming[band],
                "packet_xor_lanes": packet_xor,
                "unpin_eligible_prehash_lanes": free_prehash,
                "arithmetic_slots": dict(issue),
                "outside_packet_prehash_reads": outside_prehash,
            }
        )
    if len(owners) != sum(W * len(group) for group in groups.values()):
        raise ValueError("the census contains overlapping hash word ownership")
    return {
        "bands": len(rows),
        "tail_profiles": dict(Counter(modes.values())),
        "arithmetic_slots": len(index.refs),
        "proved_word_versions": len(owners),
        "full_packet_prehash_candidates": [row["band"] for row in rows if row["unpin_eligible_prehash_lanes"] == W],
        "rows": rows,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--kernel", type=Path, required=True)
    parser.add_argument(
        "--input-witness", type=Path, help="Previously verified packet witness to compose with the pinned donor"
    )
    parser.add_argument("--band", action="append", nargs=2, default=[], type=int, metavar=("DEPTH", "GROUP"))
    parser.add_argument(
        "--couple-packet",
        action="append",
        nargs=2,
        type=int,
        default=[],
        metavar=("DEPTH", "GROUP"),
        help="Absorb the scalar packet-root XOR",
    )
    parser.add_argument("--seconds", type=float, default=12)
    parser.add_argument("--cases", type=int, default=32)
    parser.add_argument("--witness", type=Path)
    parser.add_argument("--split-scalar", action="store_true", help="Schedule ALU lanes separately")
    parser.add_argument(
        "--unaligned-temporaries", action="store_true", help="Offer every scratch base instead of only aligned bases"
    )
    parser.add_argument("--census", action="store_true", help="Inventory every group without compiling")
    args = parser.parse_args()
    if args.cases < 1:
        parser.error("--cases must be positive")
    if args.census == bool(args.band):
        parser.error("specify either --census or one or more --band")
    capture = json.loads(args.kernel.read_text())
    verify_program(capture, json.loads(MANIFEST.read_text())["kernels"]["880"])
    tape = capture["instrs"]
    if args.input_witness:
        data = json.loads(args.input_witness.read_text())
        tape = data["instrs"] if isinstance(data, dict) else data
        _full_replay(capture["instrs"], tape, args.cases)
    if args.census:
        print(json.dumps(census(tape), indent=2))
        return
    report, witness = study(
        tape,
        {tuple(b) for b in args.band},
        args.seconds,
        args.cases,
        split_scalar=args.split_scalar,
        unaligned=args.unaligned_temporaries,
        coupled={tuple(b) for b in args.couple_packet},
    )
    if witness is not None and args.witness:
        with args.witness.open("x") as stream:
            json.dump(
                {"forest_height": 10, "batch_size": 256, "rounds": 16, "instrs": witness}, stream, separators=(",", ":")
            )
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
