"""Price the private setup of the verified native R7 pointer family."""

import argparse
from collections import Counter, defaultdict
import gzip
from hashlib import sha256
import json
from pathlib import Path
import random

import problem
from scripts import lane_role_attribution as attribution
from scripts.inspect_schedule import slot_effects
from verification.scratch_lane_demand import SLOT_ARITY, load_demand

WIDTH = 8
WHOLE_GAP = 520
DUAL16_SHA = "8ba50f954b5e9a384568285de24574fad4601a3256cc09bc87e82b3fabd2aac4"
COMMUTATIVE = {"+", "*", "^", "|", "&", "=="}
BINARY = COMMUTATIVE | {"-", "<<", ">>", "<"}
PUBLIC861_SHA = "e25422b9281428cbde21b50e12606a9d672e9c34ecf706ed186b18c98572b4d4"


def require(condition, message):
    if not condition:
        raise ValueError(message)


def digest(value):
    return sha256(json.dumps(value, separators=(",", ":")).encode()).hexdigest()


def read_tape(path, expected):
    data = path.read_bytes()
    result = json.loads(gzip.decompress(data) if data.startswith(b"\x1f\x8b") else data)
    if isinstance(result, dict):
        result = result["instrs"]
    require(digest(result) == expected, "unexpected instruction digest")
    return result


def flatten(ranges):
    return tuple(word for base, width in ranges for word in range(base, base + width))


class Scratch:
    """Exact scratch versions for the straight-line physical calendar."""

    def __init__(self, tape):
        self.tape = tape
        self.slots = {}
        self.read = {}
        self.write = {}
        self.edges = defaultdict(set)
        self.writers = defaultdict(list)
        self.uses = defaultdict(set)
        for date, bundle in enumerate(tape):
            pending = {}
            for engine, slots in bundle.items():
                require(
                    engine in SLOT_ARITY and len(slots) <= problem.SLOT_LIMITS[engine],
                    f"unsupported bundle engine or issue count at {date}: {engine}",
                )
                for index, slot in enumerate(slots):
                    ref = date, engine, index
                    require(
                        isinstance(slot, (list, tuple))
                        and bool(slot)
                        and isinstance(slot[0], str)
                        and SLOT_ARITY[engine].get(slot[0]) == len(slot)
                        and all(type(operand) is int for operand in slot[1:]),
                        f"unsupported instruction at {date}/{engine}: {slot}",
                    )
                    written, read = slot_effects(engine, slot)
                    require(
                        all(0 <= base and base + width <= problem.SCRATCH_SIZE for base, width in written + read),
                        f"scratch access out of bounds at {date}/{engine}: {slot}",
                    )
                    self.slots[ref] = slot
                    self.read[ref] = tuple(self.source(word, date) for word in flatten(read))
                    self.write[ref] = flatten(written)
                    for word in flatten(read):
                        producer = self.source(word, date)
                        self.edges[word, producer].add(ref)
                        self.uses[producer].add(ref)
                    for word in self.write[ref]:
                        require(word not in pending, "multiple writes in one source bundle")
                        pending[word] = ref
            for word, producer in pending.items():
                self.writers[word].append(producer)

    def source(self, word, tick):
        return next((ref for ref in reversed(self.writers[word]) if ref[0] < tick), None)

    def version(self, consumer, base):
        nodes = {self.source(base + lane, consumer[0]) for lane in range(WIDTH)}
        require(len(nodes) == 1 and None not in nodes, "expected an allocated full vector definition")
        return next(iter(nodes))

    def live_vector_words(self, ref):
        return tuple(word for word in self.write[ref] if self.edges[word, ref])


def r7_cover(graph):
    """Find all final R7 and prior high-anchor issues, with exact outside owners."""
    demand = load_demand(graph.tape)
    lower, high = [], []
    anchor_reads = set()
    inputs = set()
    for ref, op in graph.slots.items():
        if ref[1] != "valu" or op[0] != "multiply_add":
            continue
        _, dst, b6, stride, anchor = op
        users = graph.uses[ref]
        loads = {
            user for user in users if graph.slots[user][0] == "vload" and demand[user[0], graph.slots[user][1]] == 224
        }
        if len(loads) != WIDTH:
            continue
        require(
            all(len(graph.edges[dst + lane, ref] & loads) == 1 for lane in range(WIDTH)),
            "each R7 address needs one VLOAD",
        )
        (observer,) = users - loads
        require(graph.slots[observer][0] == "+", "missing exact R9 arithmetic observer")
        low_parent = graph.version(ref, stride)
        require(graph.slots[low_parent][0] == "vbroadcast", "changed low coefficient source")
        inputs.update(graph.source(b6 + lane, ref[0]) for lane in range(WIDTH))
        high_ref = graph.version(ref, anchor)
        require(graph.uses[high_ref] == {ref}, "high anchor cannot exclusively retire")
        hslot = graph.slots[high_ref]
        if hslot[0] == "vselect":
            _, _, b5, left, right = hslot
            parents = [graph.version(high_ref, base) for base in (left, right)]
        elif hslot[0] == "multiply_add":
            _, _, b5, multiplier, base = hslot
            require(graph.slots[graph.version(high_ref, multiplier)][0] == "vbroadcast", "changed high coefficient")
            parents = [graph.version(high_ref, base)]
        else:
            raise ValueError("unexpected high-anchor encoding")
        inputs.update(graph.source(b5 + lane, high_ref[0]) for lane in range(WIDTH))
        require(all(graph.slots[parent][0] == "vload" for parent in parents), "expected resident pointer bank")
        anchor_reads.update(parents)
        lower.append(ref)
        high.append(high_ref)
    require(len(lower) == len(high) == 32, "changed native R7 sites")
    return set(lower) | set(high), anchor_reads, inputs


def retire(graph, replaced, blocked, *, remove_local_loads=False):
    """Optimistic private producer closure with all memory writes held fixed."""
    removed = set(replaced)
    pending = set(node for target in replaced for node in graph.read[target] if node is not None)
    # Try every ready candidate on each pass. A producer is credited only
    # when all its full-slot scratch users are also in the retiring set.
    while pending:
        ready = {
            ref
            for ref in pending
            if ref not in blocked
            and graph.uses[ref] <= removed
            and (ref[1] != "load" or graph.slots[ref][0] == "const" or remove_local_loads)
            and ref[1] != "store"
        } - removed
        if not ready:
            break
        removed.update(ready)
        pending.difference_update(ready)
        pending.update(node for ref in ready for node in graph.read[ref] if node is not None and node not in removed)
    return removed


def scalar_lane(slot, word):
    op, dest, *args = slot
    if op == "vbroadcast":
        return "|", word, args[0], args[0]
    lane = word - dest
    return op, word, *(base + lane for base in args)


def sparse_jobs(graph, ref):
    """Admissible copy dates with the same input, old readers and live destination."""
    jobs = {}
    for word in graph.live_vector_words(ref):
        _, _, a, b = scalar_lane(graph.slots[ref], word)
        inputs = (a, b)
        expected = tuple(graph.source(operand, ref[0]) for operand in inputs)
        previous = graph.source(word, ref[0])
        earliest = (previous[0] + 1) if previous else 0
        earliest = max([earliest, *(read[0] for read in graph.edges[word, previous])])
        latest = min(reader[0] for reader in graph.edges[word, ref]) - 1
        jobs[ref, word] = tuple(
            tick
            for tick in range(earliest, latest + 1)
            if tuple(graph.source(operand, tick) for operand in inputs) == expected
        )
    return jobs


def match_jobs(jobs, tape, packs):
    """Match scalar copies to unused ALU ports in the source calendar."""
    slots = {}
    rescued = {date: len(refs) for date, (_, refs) in packs.items()}
    options = {
        key: [
            (date, port)
            for date in dates
            if tape[date]
            for port in range(len(tape[date].get("alu", ())) - rescued.get(date, 0), problem.SLOT_LIMITS["alu"])
        ]
        for key, dates in jobs.items()
    }

    def augment(job, seen):
        for slot in options[job]:
            if slot not in seen:
                seen.add(slot)
                if slot not in slots or augment(slots[slot], seen):
                    slots[slot] = job
                    return True
        return False

    for job in sorted(options, key=lambda key: (len(options[key]), key)):
        if not augment(job, set()):
            return None
    return {job: slot[0] for slot, job in slots.items()}


def coissue_packs(tape, date):
    """Yield existing eight-lane scalar packs with an exact vector encoding."""
    scalars = tape[date].get("alu", ())

    def normalized(slot):
        op, d, a, b = slot
        if op in COMMUTATIVE:
            a, b = min(a, b), max(a, b)
        return op, d, a, b

    known = {normalized(slot): index for index, slot in enumerate(scalars)}
    for slot in scalars:
        op, d, a, b = normalized(slot)
        if op not in BINARY:
            continue
        ports = [(op, d + lane, a + lane, b + lane) for lane in range(WIDTH)]
        if all(port in known for port in ports):
            yield (op, d, a, b), tuple((date, "alu", known[port]) for port in ports)


def lower_sparse(graph, removed, assignment, packs, moves):
    """Check every retained consumer and emit the assigned copies and coissue packs."""
    additions = defaultdict(list)
    for (ref, word), date in assignment.items():
        additions[date].append((ref, word))
    replacements = defaultdict(list)
    for ref, date in moves.items():
        replacements[date].append(ref)
    packed = {ref for _, refs in packs.values() for ref in refs}
    active = {}
    result = []
    for tick, bundle in enumerate(graph.tape):
        out = {engine: [] for engine in bundle}
        pending = {}

        def check(ref, slot):
            _, reads = slot_effects(ref[1], slot)
            observed = tuple(active.get(word) for word in flatten(reads))
            require(observed == graph.read[ref], "retained read reaches a different definition")
            for word in graph.write[ref]:
                require(word not in pending, "conflicting scratch writers")
                pending[word] = ref

        for engine, slots in bundle.items():
            for index, slot in enumerate(slots):
                ref = tick, engine, index
                if ref in removed or ref in packed or ref in moves:
                    continue
                check(ref, slot)
                out.setdefault(engine, []).append(slot)
        if tick in packs:
            slot, refs = packs[tick]
            for ref in refs:
                check(ref, graph.slots[ref])
            out.setdefault("valu", []).append(slot)
        for ref in replacements[tick]:
            slot = graph.slots[ref]
            check(ref, slot)
            out.setdefault("valu", []).append(slot)
        for ref, word in additions[tick]:
            slot = scalar_lane(graph.slots[ref], word)
            srcs = slot[2:]
            require(word not in pending, "sparse scalar issue conflicts with another physical writer")
            require(
                tuple(active.get(source) for source in srcs) == tuple(graph.source(source, ref[0]) for source in srcs),
                "sparse scalar issue reads a different definition",
            )
            pending[word] = ref
            out.setdefault("alu", []).append(slot)
        require(
            all(len(slots) <= problem.SLOT_LIMITS[engine] for engine, slots in out.items()), "issue capacity exceeded"
        )
        require(bool(out) == bool(bundle), "changed the source counted-cycle mask")
        active.update(pending)
        result.append(out)
    return result


def sparse_vector_writes(tape):
    graph = Scratch(tape)
    candidates = {
        ref: sparse_jobs(graph, ref)
        for ref, slot in graph.slots.items()
        if ref[1] == "valu" and slot[0] in BINARY | {"vbroadcast"} and len(graph.live_vector_words(ref)) < WIDTH
    }
    chosen, jobs, assignment = set(), {}, {}
    packs, moves = {}, {}

    def adjustments(ref, dates):
        yield packs, moves
        for date in dates:
            if date in packs:
                continue
            for pack in coissue_packs(tape, date):
                yield {**packs, date: pack}, moves
                # The retired vector broadcast has a vacant VALU slot.
                # Permit one pure single-slot VALU relocation into that
                # vacancy, conditional on the full version replay.
                if date != ref[0]:
                    for index, slot in enumerate(tape[date].get("valu", ())):
                        old = date, "valu", index
                        if (
                            old not in moves
                            and old not in chosen
                            and slot[0] in BINARY | {"multiply_add", "vbroadcast"}
                        ):
                            yield {**packs, date: pack}, {**moves, old: ref[0]}

    for ref in sorted(candidates, key=lambda key: (len(candidates[key]), key)):
        trial = {**jobs, **candidates[ref]}
        dates = sorted({date for allowed in candidates[ref].values() for date in allowed})
        for moved_packs, moved_ops in adjustments(ref, dates):
            placed = match_jobs(trial, tape, moved_packs)
            if placed is None:
                continue
            try:
                lower_sparse(graph, chosen | {ref}, placed, moved_packs, moved_ops)
            except ValueError:
                continue
            chosen.add(ref)
            jobs, assignment, packs, moves = trial, placed, moved_packs, moved_ops
            break
    result = lower_sparse(graph, chosen, assignment, packs, moves)
    edits = {
        "candidate_count": len(candidates),
        "narrowed_vector_writes": [
            {
                "source": ref,
                "opcode": graph.slots[ref][0],
                "scalar_words_and_dates": [(word, assignment[ref, word]) for _, word in sorted(candidates[ref])],
            }
            for ref in sorted(chosen)
        ],
        "unplaced_sparse_vector_writes": [
            {
                "source": ref,
                "opcode": graph.slots[ref][0],
                "candidate_dates": sorted({date for dates in candidates[ref].values() for date in dates}),
            }
            for ref in sorted(set(candidates) - chosen)
        ],
        "repacked_binary_lanes": packs,
        "moved_vector_slots": [[ref, tick] for ref, tick in sorted(moves.items())],
    }
    return result, edits


def count(tape):
    totals = Counter()
    for bundle in tape:
        totals.update({engine: len(slots) for engine, slots in bundle.items()})
    return dict(totals)


def pooled(totals):
    return totals.get("alu", 0) + WIDTH * totals.get("valu", 0)


def data_source(run, node):
    graph = run.g
    kind = graph.kind[node]
    if kind == "init":
        return ["entry", graph.info[node]]
    if kind == "const":
        return ["literal"]
    if kind != "jump":
        info = graph.info[node]
        op = info[5] if kind == "store" else info[4]
        return [kind, op]
    return [kind]


def setup_inventory(tape, seed, anchor_loads=()):
    """Observe every actual broadcast and the reaching kernel role of its consumers."""
    f = attribution.fp
    random.seed(seed)
    tree = f.Tree.generate(10)
    inputs = f.Input.generate(tree, 256, 16)
    image = f.build_mem_image(tree, inputs)

    def region(addr):
        return (
            "header"
            if addr < image[4]
            else "tree"
            if addr < image[5]
            else "indices"
            if addr < image[6]
            else "values"
            if addr < image[6] + 256
            else "extra"
        )

    expected, values = attribution.signatures(tree, inputs)
    attribution.extra_signatures(tree, inputs, expected)
    recorded = {}
    load_packets = {}

    class Trace(attribution.TraceMachine):
        def step(self, instr, core):
            for i, slot in enumerate(instr.get("valu", ())):
                if slot[0] == "vbroadcast":
                    operand = slot[2]
                    recorded[self.cycle, i] = core.scratch[operand], self.sp[operand]
            for i, slot in enumerate(instr.get("load", ())):
                if slot[0] == "vload":
                    address = core.scratch[slot[2]]
                    load_packets[self.cycle, i] = address, tuple(self.mem[address : address + WIDTH])
            super().step(instr, core)

    run = Trace(image, tape, region, expected)
    run.run()
    require(run.mem[image[6] : image[6] + 256] == values, "incorrect frozen Values")
    roles, _ = attribution.classify(run, region, image[6])
    graph = run.g
    readers = defaultdict(set)
    for node, deps in enumerate(graph.preds):
        for parent, _ in deps:
            readers[parent].add(node)
    inventory = defaultdict(Counter)
    lane_counts = Counter()
    record_starts = set()
    native_records = {}
    for node in run.arith:
        _, engine, _, lane, opcode, (cycle, index) = graph.info[node]
        role, rnd, *_ = roles[node]
        if (role, rnd) == ("node xor", 5):
            for parent, _ in graph.preds[node]:
                prior = graph.info[parent]
                if graph.kind[parent] == "load" and prior[4] == "vload":
                    date, issue = prior[-1]
                    address, packet = load_packets[date, issue]
                    relative = address - image[4]
                    record_starts.add(relative)
                    if anchor_loads:
                        p00, p10 = packet[3:5]
                        row, gap = divmod(p00 - image[5] - 8, 16)
                        require(0 <= row < 32 and gap == 0 and p10 == p00 - 8, "unexpected D5 anchor fields")
                        root = 31 + row
                        require(
                            packet[:3]
                            == tuple(tree.values[word] ^ 0xB55A4F09 for word in (2 * root + 1, 2 * root + 2, root)),
                            "wrong native five-field tree provenance",
                        )
                        candidate = root, p00, p10
                        require(native_records.setdefault(relative, candidate) == candidate, "ambiguous D5 record")
        if engine != "valu" or opcode != "vbroadcast":
            continue
        lane_counts[cycle, index] += bool(readers[node])
        for user in readers[node]:
            if user in roles:
                kind, r, op = roles[user][:3]
                name = f"{kind} R{r} {op}"
            else:
                name = "/".join(map(str, data_source(run, user)))
            inventory[cycle, index][name] += 1
    bank_refs = set(anchor_loads)
    bank_nodes = {
        node
        for node, kind in enumerate(graph.kind)
        if kind == "load" and (graph.info[node][-1][0], "load", graph.info[node][2]) in bank_refs
    }
    writers = {graph.preds[node][1][0] for node in bank_nodes if graph.kind[graph.preds[node][1][0]] == "store"}

    def store_ref(node):
        info = graph.info[node]
        return info[-1][0], "store", info[3]

    store_slots = {store_ref(node) for node in writers}
    shared_lanes = [
        node
        for node, kind in enumerate(graph.kind)
        if kind == "store" and store_ref(node) in store_slots and readers[node] - bank_nodes
    ]
    return {
        "seed": seed,
        "observed_anchor_load_words": len(bank_nodes),
        "observed_anchor_supplier_store_slots": sorted(store_slots),
        "observed_supplier_lanes_with_other_readers": len(shared_lanes),
        "d5_observed_starts_tree_relative": sorted(record_starts),
        "d5_observed_roots_and_anchors": native_records,
        "broadcasts": [
            {
                "issue": key,
                "value_u32": value,
                "scalar_producer": data_source(run, node),
                "source_reads_tree": bool(graph.taint[node] & attribution.T_TREE),
                "physically_read_output_lanes": lane_counts[key],
                "consumer_roles": dict(sorted(inventory[key].items())),
            }
            for key, (value, node) in recorded.items()
        ],
    }


def placement(starts, fields, width=WIDTH):
    """Exact matching of distinct fields to word positions within read windows."""
    require(fields > 0 and width >= fields, "invalid record width")
    owners = {}
    options = {row: tuple(range(start, start + width)) for row, start in enumerate(starts)}

    def augment(token, used):
        row, _ = token
        for word in options[row]:
            if word not in used:
                used.add(word)
                if word not in owners or augment(owners[word], used):
                    owners[word] = token
                    return True
        return False

    for row in options:
        for column in range(fields):
            if not augment((row, column), set()):
                return None
    return {token: word for word, token in owners.items()}


def verify_pair(original, transformed, *, independent=False):
    from upstream.tests import frozen_problem

    reports = []
    for abi in (problem, frozen_problem):
        for seed in (1, 67, 123, 9241):
            rng = random.Random(seed)
            if independent:
                image = [rng.randrange(1 << 32) for _ in range(128)]
                expected = list(image)
                expected[45] = 45
                expected[64:72] = [image[i] ^ image[8 + i] for i in range(WIDTH)]
            else:
                tree = abi.Tree(10, [rng.randrange(1 << 30) for _ in range(2047)])
                inputs = abi.Input([0] * 256, [rng.randrange(1 << 30) for _ in range(256)], 16)
                image = abi.build_mem_image(tree, inputs)
            before = abi.Machine(image, original, abi.DebugInfo({}))
            after = abi.Machine(image, transformed, abi.DebugInfo({}))
            before.run()
            after.run()
            require(before.mem == after.mem, "sparse broadcast rewrite changed the complete memory")
            require(before.cycle == after.cycle, "sparse broadcast rewrite changed the makespan")
            if independent:
                require(after.mem == expected, "independent vector/scalar fixture output differs")
            else:
                expected = list(image)
                for _ in abi.reference_kernel2(expected):
                    pass
                values = image[6]
                require(after.mem[values : values + 256] == expected[values : values + 256], "reference mismatch")
                require(after.mem[: image[5]] == image[: image[5]], "protected prefix changed")
                require(after.mem[values + 256 :] == image[values + 256 :], "protected tail changed")
            reports.append({"abi": abi.__name__, "seed": seed, "cycles": after.cycle})
    return reports


def independent_fixture():
    """An arbitrary wordwise XOR, with a saturated ALU bundle and one live broadcast lane."""
    return [
        {"load": [("const", 2, 0), ("const", 3, 8)]},
        {"load": [("vload", 16, 2), ("vload", 24, 3)]},
        {"load": [("const", 0, 45), ("const", 1, 64)]},
        {
            "alu": [("^", 32 + i, 16 + i, 24 + i) for i in range(WIDTH)]
            + [("+", 48 + i, 16 + i, 24 + (i + 2) % WIDTH) for i in range(4)],
            "valu": [("vbroadcast", 80, 0)],
        },
        {"store": [("vstore", 1, 32), ("store", 0, 83)]},
    ]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("native", type=Path)
    parser.add_argument("reference", type=Path)
    parser.add_argument("--output-tape", type=Path)
    opts = parser.parse_args()
    native = read_tape(opts.native, DUAL16_SHA)
    donor = read_tape(opts.reference, PUBLIC861_SHA)
    scratch = Scratch(native)
    removed, bank_loads, semantic_inputs = r7_cover(scratch)
    native_samples = [setup_inventory(native, seed, bank_loads) for seed in (123, 9241)]
    donor_samples = [setup_inventory(donor, seed) for seed in (123, 9241)]
    rows = sorted(set().union(*(set(sample["d5_observed_starts_tree_relative"]) for sample in native_samples)))
    require(len(rows) == 32, "unsampled native D5 row")
    require(placement(rows, 5) is not None, "original five-field geometry must fit")
    require(placement(rows, 7) is None, "unexpected four-pointer fit")
    pair = next((a, b) for a, b in zip(rows, rows[1:]) if b - a < 6)
    require(placement(pair, 7) is None and placement((0, 6), 7) is not None, "independent placement controls diverge")
    for sample in native_samples:
        (root_a, p00_a, _), (root_b, p00_b, _) = (sample["d5_observed_roots_and_anchors"][row] for row in pair)
        require(root_a != root_b and abs(p00_a - p00_b) >= 16, "witness rows do not demand distinct fields")

    fixed_memory = retire(scratch, removed, semantic_inputs)
    relax_loads = retire(scratch, removed, semantic_inputs, remove_local_loads=True)
    bank_stores = {ref for row in native_samples for ref in row["observed_anchor_supplier_store_slots"]}
    relax_stores = retire(scratch, removed | bank_stores, semantic_inputs, remove_local_loads=True)
    actual_alternatives = set(relax_loads) - removed
    before = count(native)
    transformed, edits = sparse_vector_writes(native)
    after = count(transformed)
    require(pooled(after) < pooled(before), "no physical sparse improvement")
    samples = verify_pair(native, transformed)
    fixture = independent_fixture()
    fresh, fresh_edits = sparse_vector_writes(fixture)
    require(pooled(count(fixture)) - pooled(count(fresh)) == 7, "unmatched independent fixture transformation")
    fresh_replay = verify_pair(fixture, fresh, independent=True)
    ideal_r7 = pooled(Counter(ref[1] for ref in relax_loads))
    changed_bcasts = {tuple(row["source"]) for row in edits["narrowed_vector_writes"]}
    supporting_edits = {ref for _, refs in edits["repacked_binary_lanes"].values() for ref in refs}
    supporting_edits.update(ref for ref, _ in edits["moved_vector_slots"])
    require(
        (changed_bcasts | supporting_edits).isdisjoint(relax_stores), "double counted local setup or sparse support"
    )
    physical_gain = pooled(before) - pooled(after)
    if opts.output_tape:
        with opts.output_tape.open("xb") as output:
            output.write(json.dumps(transformed, separators=(",", ":")).encode())
    print(
        json.dumps(
            {
                "native_sha256": DUAL16_SHA,
                "reference_sha256": PUBLIC861_SHA,
                "actual_native_broadcasts": native_samples,
                "actual_donor_broadcasts": donor_samples,
                "native_d5_starts": rows,
                "incompatible_seven_field_window_pair": pair,
                "pair_distinct_words_required": 14,
                "pair_union_words_available": pair[1] - pair[0] + WIDTH,
                "r7_outputs_provided_for_free": 32,
                "r7_address_operand_branch_producers_retained": len(semantic_inputs),
                "existing_native_loads_of_anchor_operands": len(bank_loads),
                "ideal_r7_fixed_memory_retirement": dict(Counter(ref[1] for ref in fixed_memory)),
                "ideal_r7_allow_dead_load_retirement": dict(Counter(ref[1] for ref in relax_loads)),
                "ideal_r7_shared_setup_or_loads": [[ref, scratch.slots[ref]] for ref in sorted(actual_alternatives)],
                "ideal_r7_pooled_gain": ideal_r7,
                "ideal_r7_plus_observed_store_retirement": dict(Counter(ref[1] for ref in relax_stores)),
                "ideal_r7_plus_observed_store_pooled_gain": pooled(Counter(ref[1] for ref in relax_stores)),
                "before": before,
                "after_sparse": after,
                "sparse_pooled_gain": physical_gain,
                "sparse_edits": edits,
                "physical_tape_sha256": digest(transformed),
                "full_replays": samples,
                "joint_optimistic_arithmetic_gap": WHOLE_GAP - ideal_r7 - physical_gain,
                "joint_optimistic_gap_even_granting_observed_bank_stores": (
                    WHOLE_GAP - pooled(Counter(ref[1] for ref in relax_stores)) - physical_gain
                ),
                "independent": {
                    "before": count(fixture),
                    "after": count(fresh),
                    "edits": fresh_edits,
                    "replays": fresh_replay,
                },
            },
            indent=2,
            sort_keys=True,
        )
    )


if __name__ == "__main__":
    main()
