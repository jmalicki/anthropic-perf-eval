"""Bind existing conditional STOREs to their physical consumers on both ABIs."""

import argparse
from collections import Counter, defaultdict
from hashlib import sha256
import json
from pathlib import Path
import random
import sys

from problem import VLEN
from upstream.tests import frozen_problem
import problem
from verification.scratch_lane_demand import load_demand

RESEARCH = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(RESEARCH / "scatter-alias-retiming"))
sys.path.insert(0, str(RESEARCH / "ssa-gather-fields"))
from packed_placement import Physical
from source_frame import prove


def require(b, msg):
    if not b:
        raise ValueError(msg)


def classify(graph):
    reads = {}
    stores = {}
    for opid, ref in graph.refs.items():
        if ref[1] not in ("store", "load"):
            continue
        info = (graph.ssa.get(opid, {}) or {}).get("source_info") or {}
        visit = info.get("round")
        if (visit, info.get("phase")) not in ((6, "xor"), (7, "tree_access")):
            continue
        kind = graph.slot(ref)[0]
        if kind == "vload":
            reads[ref] = visit
        if kind == "store":
            stores[ref] = visit
    demand = load_demand(graph.tape)
    require(all(demand[ref[0], graph.slot(ref)[1]] == (1 << VLEN) - 1 for ref in reads), "unused reload lanes")
    return reads, stores


def static(graph, header, bank_reads, bank_stores):
    last = defaultdict(set)
    owners = {}
    ranges = defaultdict(set)
    others = set()

    def observe(t, scratch, memory):
        bundle = graph.tape[t]
        for j, op in enumerate(bundle.get("load", ())):
            if op[0] == "const":
                continue
            ref = t, "load", j
            starts = scratch[op[2]].values
            require(bool(starts), "unknown LOAD address")
            if ref in bank_reads:
                require(len(starts) == 1, "nonconstant bank reload")
                start = next(iter(starts))
                for k in range(VLEN):
                    owners[ref, k] = set(last[start + k])
            else:
                # Only words with existing scoped writes can contribute.
                for base in starts:
                    for k in range(VLEN if op[0] == "vload" else 1):
                        others.update(last.get(base + k, ()))
        for j, op in enumerate(bundle.get("store", ())):
            ref = t, "store", j
            starts = scratch[op[1]].values
            require(bool(starts), "unknown STORE address")
            width = VLEN if op[0] == "vstore" else 1
            for a in {base + k for base in starts for k in range(width)}:
                if all(base <= a < base + width for base in starts):
                    last[a] = set()
                if ref in bank_stores:
                    last[a].add(ref)
                    ranges[ref].add(a - header)

    prove(graph.tape, header, observe=observe)
    require(owners and (all(owners.values())), "bank lane has no supplier")
    remaining = set().union(*last.values())
    return owners, others, remaining, ranges


def trace(graph, abi, seed, bank_reads, bank_stores, witnesses, found, omit=None):
    rng = random.Random(seed)
    tree = abi.Tree(10, [rng.getrandbits(32) for _ in range(2047)])
    inp = abi.Input([0] * 256, [rng.getrandbits(32) for _ in range(256)], 16)
    image = abi.build_mem_image(tree, inp)
    code = graph.tape
    final = list(image)
    for _ in abi.reference_kernel2(final):
        pass
    if omit is not None:
        t, e, i = omit
        code = list(code)
        code[t] = {**code[t], e: [op for j, op in enumerate(code[t][e]) if j != i]}
        machine = abi.Machine(image, code, abi.DebugInfo({}))
        machine.run()
        return sum(
            a != b
            for a, b in zip(machine.mem[image[6] : image[6] + 256], final[image[6] : image[6] + 256], strict=True)
        )
    last = {}

    class Trace(abi.Machine):
        def step(self, bundle, core):
            t = self.cycle
            for j, op in enumerate(bundle.get("load", ())):
                ref = t, "load", j
                if ref not in bank_reads:
                    continue
                base = core.scratch[op[2]]
                for k in range(VLEN):
                    writer, before, after = last[base + k]
                    require(self.mem[base + k] == after, "wrong pre-bundle memory version")
                    found[ref, k].add(writer)
                    if before != after:
                        witnesses.setdefault(writer, (seed, ref, k))
            for j, op in enumerate(bundle.get("store", ())):
                ref = t, "store", j
                base = core.scratch[op[1]]
                for k in range(VLEN if op[0] == "vstore" else 1):
                    a = base + k
                    before = last[a][2] if a in last else self.mem[a]
                    after = core.scratch[op[2] + k]
                    last[a] = (ref, before, after)
            super().step(bundle, core)

    machine = Trace(image, code, abi.DebugInfo({}))
    machine.run()
    require(
        machine.cycle == len(code) and machine.mem[image[6] : image[6] + 256] == final[image[6] : image[6] + 256],
        "source result mismatch",
    )
    require(
        machine.mem[: image[5]] == image[: image[5]] and machine.mem[image[6] + 256 :] == image[image[6] + 256 :],
        "source protected frame differs",
    )


def measure(program, max_seeds, check_deletions):
    source = json.loads((program / "ssa.json").read_bytes())
    tape = json.loads((program / "kernel.json").read_bytes())["instrs"]
    graph = Physical(source, tape)
    reads, stores = classify(graph)
    result = {}
    for h, abi in ((7, frozen_problem), (8, problem)):
        owners, extra, remaining, ranges = static(graph, h, reads, stores)
        seen = defaultdict(set)
        witness = {}
        for seed in range(max_seeds):
            trace(graph, abi, seed, reads, stores, witness, seen)
            if witness.keys() >= stores.keys():
                break
        require(all(ws <= owners[port] for port, ws in seen.items()), "observed writer missing from proof")
        summary = {}
        for visit in (6, 7):
            offers = {p: v for p, v in owners.items() if reads[p[0]] == visit}
            virtual = set().union(*offers.values())
            wanted = {w for w in stores if stores[w] == visit}
            require(virtual == wanted, "bank routes span unexpected stores")
            missing = wanted - witness.keys()
            wrong = []
            mutations = Counter()
            if check_deletions:
                for w in sorted(wanted - missing):
                    n = trace(graph, abi, witness[w][0], reads, stores, witness, seen, omit=w)
                    mutations[n] += 1
                    if not n:
                        wrong.append(w)
            summary[visit] = dict(
                bank_loads=len(offers) // VLEN,
                stores=len(wanted),
                possible_writers_per_lane=dict(sorted(Counter(map(len, offers.values())).items())),
                other_possible_load_observers=len(wanted & extra),
                stores_possibly_observable_at_exit=len(wanted & remaining),
                stores_by_possible_destinations=dict(sorted(Counter(len(ranges[w]) for w in wanted).items())),
                witness_sha256=sha256(
                    json.dumps([(w, witness[w]) for w in sorted(wanted - missing)], separators=(",", ":")).encode()
                ).hexdigest(),
                witnessed_changed_store=len(wanted) - len(missing),
                missing=sorted(missing),
                changed_final_values_on_deletion=dict(sorted(mutations.items())),
                unchanged_on_deletion=wrong,
            )
        result[h] = dict(seeds=seed + 1, rounds=summary)
    return dict(source_sha256=sha256(json.dumps(tape, separators=(",", ":")).encode()).hexdigest(), headers=result)


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("program", type=Path)
    p.add_argument("output", type=Path)
    p.add_argument("--seeds", type=int, default=64)
    p.add_argument(
        "--delete", action="store_true", help="run one physical single-store deletion per witnessed writer and ABI"
    )
    args = p.parse_args()
    args.output.write_text(json.dumps(measure(args.program, args.seeds, args.delete), indent=2) + "\n")
