"""Discover three-field packed lookups in ordered canonical SSA."""

import argparse
from collections import Counter, defaultdict, deque
from hashlib import sha256
from itertools import product
import json
from pathlib import Path

import numpy as np

from discover import Index, MASK, OutsideGrammar, destination, register
from verification.kernel_dataflow import normalize_ssa_placement, ssa_values, subprogram_boundary
from verification.ssa_equivalence import Layout, NormTerms, _TemporalMemory, recorded_shape

WIDTH = 8


class Refused(ValueError):
    """The source or lookup is outside the proven grammar."""


class Consumers:
    """Resolve the actual lanes used by each operation, including assembled vectors."""

    def __init__(self, index, source):
        self.index = index
        self.groups = {int(key): lanes for key, lanes in source["vector_group_lanes"].items()}
        self.uses = defaultdict(list)
        for position, op in enumerate(index.ops):
            if op["opcode"] == "demanded_packet_select":
                *args, encoded = op["srcs"]
                tag = encoded["Imm"]
                if len(args) != 5 or tag not in range(4):
                    raise Refused("unrecognized demanded packet selector")
                self.add(position, 0, args[0], range(tag % 2, WIDTH, 2))
                for port, arg in enumerate(args[1:], 1):
                    self.add(position, port, arg, (6, 7) if tag >= 2 else (0, 1))
            else:
                for port, arg in enumerate(op["srcs"]):
                    if "VReg" in arg:
                        lanes = range(WIDTH) if register(arg)[1] == "vector" else (0,)
                        self.add(position, port, arg, lanes)

    def token(self, reg, lane=0):
        if reg in self.index.defs:
            return reg, lane
        vid, width = reg
        if width == "vector":
            return self.token((self.groups[vid][lane], "scalar"))
        owner, offset = self.index.owners.get(vid, (None, None))
        if owner in self.index.defs:
            return owner, offset
        if vid == 0:
            return reg, 0
        raise Refused(f"unresolved source lane {reg}")

    def add(self, position, port, arg, lanes):
        for lane in lanes:
            self.uses[self.token(register(arg), lane)].append((position, port))

    def ports(self, load_position):
        loaded = destination(self.index.ops[load_position])
        roles = [self.uses[(loaded, lane)] for lane in range(WIDTH)]
        if any(roles[3:]) or [len(uses) for uses in roles[:3]] != [1, 1, 1]:
            raise Refused("one-use child pair and root with unused padding required")
        (child1,), (child2,), (root,) = roles[:3]
        if child1 != child2 or child1[1] not in range(1, 5):
            raise Refused("child fields do not share one demanded packet port")
        op = self.index.ops[child1[0]]
        root_op = self.index.ops[root[0]]
        if op["opcode"] != "demanded_packet_select" or root_op["opcode"] != "^":
            raise Refused("child select or root mixing absent")
        tag = op["srcs"][-1]["Imm"]
        lane = 2 * (child1[1] - 1) + tag % 2
        mixed = self.uses[(destination(op), lane)]
        if len(mixed) != 1 or self.index.ops[mixed[0][0]]["opcode"] != "^":
            raise Refused("selected child does not reach one XOR")
        return {
            "root_xor": root_op["id"],
            "child_select": op["id"],
            "selector": register(op["srcs"][0])[0],
            "selector_lane": lane,
            "child_xor": self.index.ops[mixed[0][0]]["id"],
        }


class ObservedMemory:
    """Bind temporal SSA memory callbacks to source locations and fixed last writers."""

    def __init__(self, terms, ops, watched):
        self.image = _TemporalMemory(terms)
        self.watched_words = {word for words in watched.values() for word in words}
        self.conditional_writes = 0
        self.events = deque()
        self.clock = {op["id"]: op["cycle"] for op in ops}
        self.watched = watched
        self.reads = {}
        self.writers = defaultdict(list)
        for op in ops:
            direction = {"vload": "read", "load": "read", "vstore": "write", "store": "write"}.get(op["opcode"])
            if direction:
                count = WIDTH if op["opcode"].startswith("v") else 1
                self.events.extend((direction, op["id"], lane) for lane in range(count))

    def event(self, direction):
        if not self.events or self.events[0][0] != direction:
            raise Refused("unexpected memory operation during ordered SSA execution")
        _, op_id, lane = self.events.popleft()
        return op_id, lane

    def store(self, address, value):
        op_id, _ = self.event("write")
        target = self.image.terms.const_value(address)
        if target is None:
            try:
                possible = self.image.destinations(address)
            except ValueError as error:
                raise Refused("cannot establish conditional write footprint") from error
            if any(word < self.image.terms.layout.indices_p or word in self.watched_words for word in possible):
                raise Refused("conditional write may touch the input header, tree or a watched table")
            self.conditional_writes += 1
        else:
            self.writers[target].append(op_id)
        # Updating a conditional word reads its previous value internally. Only
        # callbacks from the SSA interpreter consume the source event stream.
        self.image.store(address, value)

    def load(self, address):
        op_id, lane = self.event("read")
        if op_id in self.watched and lane == 0:
            words = self.watched[op_id]
            self.reads[op_id] = (
                address,
                self.image.immutable_sources(words),
                tuple(self.writers[word][-1] if self.writers[word] else None for word in words),
            )
        return self.image.load(address)


def last_writer_visible(memory, loc, writer, load):
    """Check all fixed writes for the source's recorded read-before-write machine order."""
    read_tick = memory.clock[load]
    write_tick = memory.clock[writer]
    if read_tick is None or write_tick is None:
        return False
    if write_tick >= read_tick:
        raise Refused("table producer has not committed by read tick")
    for other in memory.writers[loc]:
        tick = memory.clock[other]
        if tick is None or (other != writer and write_tick <= tick < read_tick):
            raise Refused("different physical last writer")
    return True


def gather_candidates(index, consumers):
    candidates = {}
    rejected = Counter()
    for address, loads in index.gathers.items():
        try:
            parents, bits = index.leaves(address)
            if parents or len(bits) != 3:
                raise Refused("address does not depend on three direct Boolean keys")
            arms = tuple(
                index.arm(address, None, dict(zip(bits, mask, strict=True))) for mask in product((0, 1), repeat=3)
            )
            if len({arm.offset for arm in arms}) != 8 or len({arm.terms for arm in arms}) != 1:
                raise Refused("address arms lack one shared affine anchor and eight offsets")
            ports = [consumers.ports(load) for load in loads]
        except OutsideGrammar:
            rejected["address outside finite grammar"] += 1
        except Refused as exc:
            rejected[str(exc)] += 1
        else:
            candidates[address] = bits, arms, loads, ports
    return candidates, rejected


def source_control(source):
    """Returns the same address/consumer graph with the first table payload changed."""
    store = next(op for op in source["ssa_ops"] if op["opcode"] == "vstore")
    vec, _ = register(store["srcs"][1])
    lane = source["vector_group_lanes"][str(vec)][0]
    old = next(op for op in source["ssa_ops"] if destination(op) == (lane, "scalar"))
    if old["opcode"] != "^":
        raise Refused("the mutation requires an assembled XOR payload")
    patched = {**old, "srcs": [old["srcs"][0]] * 2}
    return {**source, "ssa_ops": [patched if op is old else op for op in source["ssa_ops"]]}


def discover(source, layout):
    source = normalize_ssa_placement(source)
    # An unresolved preamble live-in or dead definition lacks the full-source
    # provenance this proof uses. Explicit scratch outputs must be rooted.
    if any(subprogram_boundary(source)) or any(op["cycle"] is not None and op["cycle"] < 0 for op in source["ssa_ops"]):
        raise Refused("expected a complete, live SSA export")
    index = Index(source)
    candidates, rejected = gather_candidates(index, Consumers(index, source))
    # First pass treats memory as opaque beyond the fixed entry image. Anchor
    # terms must separately have exactly the same value in the temporal pass.
    terms = NormTerms(layout, np.empty((0, layout.mem_size), dtype=np.uint64), temporal_memory=True)
    before = ssa_values(source, terms)

    def row_bases(arms, values):
        result = []
        for arm in arms:
            value = arm.offset
            for key, coefficient in arm.terms:
                anchor = terms.const_value(values.values[int(key[1:])][0])
                if anchor is None:
                    raise Refused("table anchor is not constant under this ABI")
                value = (value + coefficient * anchor) & MASK
            result.append(value)
        return result

    watched, in_scope = {}, {}
    for address, (_, arms, loads, _) in candidates.items():
        try:
            starts = row_bases(arms, before)
            ordered = sorted(starts)
            if ordered != list(range(ordered[0], ordered[0] + 24, 3)):
                raise Refused("eight three-stride rows required")
            if ordered[0] < 0 or ordered[-1] + WIDTH > layout.mem_size:
                raise Refused("full physical VLOAD outside the image")
            words = tuple(range(ordered[0], ordered[0] + 24))
        except Refused as exc:
            rejected[str(exc)] += 1
            continue
        in_scope[address] = starts, words
        for position in loads:
            watched[index.ops[position]["id"]] = words
    terms.traps.clear()
    memory = ObservedMemory(terms, index.ops, watched)
    values = ssa_values(source, terms, memory)
    if memory.events or terms.traps:
        raise Refused(f"uncertified memory execution ({len(memory.events)} events, {len(terms.traps)} traps)")

    if any(target < layout.indices_p for target in memory.writers):
        raise Refused("entry header and original tree must stay immutable")

    records = []
    for address, (starts, words) in in_scope.items():
        bits, arms, loads, ports = candidates[address]
        try:
            if starts != row_bases(arms, values):
                raise Refused("temporal writes affect the table anchor")
            loads = [index.ops[position] for position in loads]
            all_writers, owners, origins = set(), set(), None
            schedule_checked = True
            for load, address_term in zip(loads, values.values[address[0]], strict=True):
                observed_term, provenance, writers = memory.reads[load["id"]]
                if observed_term != address_term:
                    raise Refused("callback address differs from SSA address lane")
                if provenance is None or None in writers:
                    raise Refused("missing unique immutable source for every table word")
                current, mask = provenance
                table = [word - layout.forest_p for word in current]
                parents = set()
                for child1, child2, root in zip(table[::3], table[1::3], table[2::3], strict=True):
                    if not (
                        0 <= root < layout.n_nodes
                        and child1 == 2 * root + 1
                        and child2 == 2 * root + 2 < layout.n_nodes
                    ):
                        raise Refused("table words do not have root and ordered child provenance")
                    parents.add(root)
                if len(parents) != 8 or max(parents) - min(parents) != 7:
                    raise Refused("eight consecutive source parents required")
                if origins is not None and origins != (table, mask):
                    raise Refused("lanes see different table contents")
                origins = table, mask
                for word, writer in zip(words, writers, strict=True):
                    schedule_checked &= last_writer_visible(memory, word, writer, load["id"])
                all_writers.update(writers)
                owners.add(writers)
            if len(owners) != 1:
                raise Refused("lanes see different table versions")
        except Refused as exc:
            rejected[str(exc)] += 1
            continue

        records.append(
            {
                "address_def": index.op(address)["id"],
                "annotation": loads[0].get("source_info", {}),
                "key_defs": [index.op(key)["id"] for key in bits],
                "key_to_row": [(start - words[0]) // 3 for start in starts],
                "table_base_indices_relative": words[0] - layout.indices_p,
                "tree_origin_field_order": origins[0],
                "xor_mask": origins[1],
                "writer_ids": sorted(all_writers),
                "all_table_word_writers": [memory.writers[word] for word in words],
                "source_vloads": [op["id"] for op in loads],
                "known_abi_calendar_checked": schedule_checked,
                "consumer_ports": ports,
            }
        )
    return {
        "header_pointers": [layout.forest_p, layout.indices_p, layout.values_p],
        "gather_groups": len(index.gathers),
        "finite_shape_candidates": len(candidates),
        "fixed_store_word_events": sum(map(len, memory.writers.values())),
        **({"disjoint_conditional_store_word_events": memory.conditional_writes} if memory.conditional_writes else {}),
        "rejected": dict(sorted(rejected.items())),
        "records": records,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("--sha256", required=True)
    parser.add_argument("--changed-payload", action="store_true")
    args = parser.parse_args()
    data = args.source.read_bytes()
    digest = sha256(data).hexdigest()
    if digest != args.sha256:
        parser.error(f"SHA-256 mismatch: obtained {digest}")
    source = json.loads(data)
    shape = recorded_shape(source)
    if shape is None:
        parser.error("source is missing run shape")
    if args.changed_payload:
        source = source_control(source)
    result = {
        "source_sha256": digest,
        "changed_payload_control": args.changed_payload,
        "layouts": [discover(source, Layout.from_params(*shape, upstream=u)) for u in (False, True)],
    }
    print(json.dumps(result, indent=2, sort_keys=True))


if __name__ == "__main__":
    main()
