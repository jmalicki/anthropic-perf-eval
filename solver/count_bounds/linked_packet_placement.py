"""Find linked packet tables in compiler SSA and enumerate linear input-bank placements."""

from collections import Counter
from copy import deepcopy
from dataclasses import dataclass
from functools import lru_cache
from itertools import product

from . import affine_gather_sources as affine
from .leased_records import inventory
from .record_layouts import verify_shape


@dataclass(frozen=True)
class Table:
    depth: int
    start: int
    stored: int
    trailing: int
    capacity: int


def linear_tables(records, batch):
    tables = {}
    for r in records:
        supported = {"depth", "offset", "fields", "lease_values", "stride"}
        if (
            r.keys() - supported
            or len(r["fields"]) != 3
            or set(r["fields"]) != {0, 1, 2}
            or not isinstance(r.get("lease_values", False), bool)
        ):
            raise ValueError("requires a closed set of ordinary three-field linear records")
        d = r["depth"]
        stride = r.get("stride", 3)
        if (
            type(d) is not int
            or not 0 <= d < 32
            or type(r["offset"]) is not int
            or r["offset"] < 0
            or d in tables
            or type(stride) is not int
            or not 3 <= stride <= 8
        ):
            raise ValueError("invalid or duplicated table")
        tables[d] = Table(d, r["offset"], stride * (1 << d), 8 - stride, batch * (1 + bool(r.get("lease_values"))))
    return tables


def producer_coverage(index, tables, nodes, batch):
    """Prove the two header interpretations, all gather starts and reaching staged cells."""

    if (0, "scalar") in index.defs or 0 in index.owners:
        raise ValueError("expected the immutable SSA zero register")
    first_store = next((i for i, op in enumerate(index.ops) if op["engine"] == "store"), len(index.ops))

    def header(reg, lane, h):
        if index.defs[reg] >= first_store:
            raise ValueError("header address live-in follows an unproved store")
        return {4: h, 5: h + nodes, 6: h + nodes + batch}[lane]

    @lru_cache(None)
    def scalar(v, h):
        if v == (0, "scalar"):
            return 0
        if v not in index.defs:
            source = index.owners.get(v[0])
            if source:
                vector, lane = source
                op = index.op(vector)
                if lane in (4, 5, 6) and op["opcode"] == "vload" and affine.register(op["srcs"][0]) == (0, "scalar"):
                    return header(vector, lane, h)
            raise ValueError(f"unproved scalar source {v}")
        op = index.op(v)
        if op["opcode"] in ("const", "const_choice"):
            return op["srcs"][0]["Imm"]

        def arg(i):
            x = op["srcs"][i]
            return x["Imm"] if "Imm" in x else scalar(affine.register(x), h)

        a = arg(0)
        if op["opcode"] == "load" and a in (4, 5, 6):
            return header(v, a, h)
        if op["opcode"] not in ("+", "add_imm", "-"):
            raise ValueError(f"unsupported stage address {op['opcode']}")
        b = arg(1)
        if op["opcode"] in ("+", "add_imm"):
            return (a + b) & affine.MASK
        return (a - b) & affine.MASK

    @lru_cache(None)
    def starts(v, h):
        parents, bits = index.leaves(v)
        if len(parents) > 1 or len(bits) > 3:
            raise ValueError("unproved gather domain")
        parent = next(iter(parents), None)
        previous = starts(parent, h) if parent else (0,)
        out = set()
        for choice in product((0, 1), repeat=len(bits)):
            expr = index.arm(v, parent, dict(zip(bits, choice)))
            fixed = expr.offset
            coeff = 0
            for name, k in expr.terms:
                if name == "previous_address":
                    coeff = k
                elif name.startswith("s"):
                    fixed += k * scalar((int(name[1:]), "scalar"), h)
                else:
                    raise ValueError("untyped term")
            out.update((fixed + coeff * x) & affine.MASK for x in previous)
        return out

    ids = {op["id"]: op for op in index.ops}
    covered = Counter()
    proven = set()
    for v, gathers in index.gathers.items():
        regions = [index.ops[j].get("region", {}) for j in gathers]
        first = regions[0]
        if first.get("kind") != "tree_access:gather" or first.get("depth") not in tables:
            continue
        if any(r != first for r in regions):
            raise ValueError("mixed packet provenance")
        tab = tables[first["depth"]]
        stride = tab.stored // (1 << tab.depth)
        for h in (7, 8):
            expected = {h + nodes + tab.start + k * stride for k in range(1 << tab.depth)}
            if starts(v, h) != expected:
                raise ValueError("descriptor disagrees with actual SSA gather")
            for j in gathers:
                cells = set()
                for m in index.ops[j].get("mem_deps", ()):
                    if m["kind"] != "raw":
                        continue
                    store = ids[m["source"]]
                    if store["opcode"] != "vstore":
                        raise ValueError("unsupported reaching table writer")
                    addr = scalar(affine.register(store["srcs"][0]), h)
                    cells.update(range(addr, addr + 8))
                if any(not {a, a + 1, a + 2} <= cells for a in expected):
                    raise ValueError("descriptor has no full setup store coverage")
        covered[tab.depth] += len(gathers)
        proven.update(gathers)
    tagged = {
        i
        for i, op in enumerate(index.ops)
        if op["opcode"] == "vload"
        and (region := op.get("region") or {}).get("kind") == "tree_access:gather"
        and region.get("depth") in tables
    }
    if proven != tagged or set(covered) != set(tables):
        raise ValueError("missing emitted table")
    return covered


def discover(export, records):
    idx = affine.Index(export)
    links = Counter()
    for prev, target, bits, arms in affine.families(idx):
        rows = []
        for pointer in (prev, target):
            region = [idx.ops[i].get("region", {}) for i in idx.gathers[pointer]]
            if any(r.get("kind") != "tree_access:gather" or r != region[0] for r in region):
                break
            rows.append(region[0].get("depth"))
        if len(rows) != 2 or not all(d in records for d in rows):
            continue
        coeff = dict(arms[0].terms)
        # Check the scalar basis is a real header VLOAD's Indices lane.
        scalar = [name for name in coeff if name.startswith("s")]
        if len(scalar) != 1:
            continue
        owner = idx.owners.get(int(scalar[0][1:]))
        if not owner or owner[1] != 5:
            continue
        basis = idx.op(owner[0])
        if basis["opcode"] != "vload" or affine.register(basis["srcs"][0]) != (0, "scalar"):
            continue
        a = coeff["previous_address"]
        b = coeff[scalar[0]]
        if (a + b) & affine.MASK != 1:
            continue
        links[(*rows, a, (b + (1 << 31)) % (1 << 32) - (1 << 31))] += 1
    return links


def translations(tables, moving, batch, *, allow_values=False):
    # Enumerate a displacement for the linked component and another for all other
    # packet tables together. Explicit enablement allows the native compiler to protect consumed Values.
    other = set(tables) - set(moving)

    def domain(group):
        return range(
            max(-tables[d].start for d in group),
            min(
                (2 * batch if allow_values else tables[d].capacity)
                - tables[d].start
                - tables[d].stored
                - tables[d].trailing
                for d in group
            )
            + 1,
        )

    valid = []
    for shift in domain(moving):
        for rest in domain(other) if other else (0,):
            placed = {d: t.start + (shift if d in moving else rest) for d, t in tables.items()}
            ordered = sorted(placed, key=placed.__getitem__)
            if all(placed[a] + tables[a].stored <= placed[b] for a, b in zip(ordered, ordered[1:])):
                valid.append((shift, rest))
    return valid


def apply(records, moving, delta, rest, batch):
    result = deepcopy(records)
    for r in result:
        t = linear_tables([r], batch)[r["depth"]]
        r["offset"] += delta if r["depth"] in moving else rest
        if r["offset"] + t.stored + t.trailing > batch:
            r["lease_values"] = True
    return result


def offers(export, records, nodes, batch, *, allow_values=False):
    """Return all equal-displacement offers for each structurally linked table pair.

    Each result is a fresh frontend descriptor list. The caller passes the result to
    normal packet emission, which validates the memory contract and recomputes every
    setup dependency and downstream address, including nonmoving R9/R10 uses.
    """
    tables = linear_tables(records, batch)
    if nodes <= 0 or batch <= 0 or not tables or max(tables) >= nodes.bit_length():
        raise ValueError("invalid packet dimensions")
    verify_shape(export, records)
    coverage = producer_coverage(affine.Index(export), tables, nodes, batch)
    links = discover(export, tables)
    candidates = {}
    for pair in sorted({k[:2] for k in links}):
        for delta, neighbor in translations(tables, pair, batch, allow_values=allow_values):
            candidates[pair, delta, neighbor] = apply(records, pair, delta, neighbor, batch)
    return coverage, links, candidates


def verify_fields(source, materialized, before, after):
    """Compare the symbolic tree words written by both native record producers after translation."""
    if (
        source["run_options"].get("packet_records") != before
        or materialized["run_options"].get("packet_records") != after
    ):
        raise ValueError("verified records must match their respective compiler programs")
    old_shape = {r["depth"]: r for r in before}
    new_shape = {r["depth"]: r for r in after}
    if old_shape.keys() != new_shape.keys():
        raise ValueError("table set changed")
    for depth, record in old_shape.items():
        old = {k: v for k, v in record.items() if k not in {"offset", "lease_values"}}
        new = {k: v for k, v in new_shape[depth].items() if k not in {"offset", "lease_values"}}
        if old != new:
            raise ValueError("table geometry or payload order changed")
    batch = source["run_options"]["batch_size"]
    tables = linear_tables(before, batch)
    original, _, old = inventory(source, with_fields=True, aligned_setup=False)
    emitted, _, new = inventory(materialized, with_fields=True, aligned_setup=False)
    if sorted(original["store_data"]) != sorted(emitted["store_data"]):
        raise ValueError("output STORE footprint changed")
    expected = {}
    for depth, tab in tables.items():
        for i in range(tab.stored):
            dst = new_shape[depth]["offset"] + i
            if dst in expected or tab.start + i not in old:
                raise ValueError("missing or overlapping staged word")
            expected[dst] = old[tab.start + i]
    if len(expected) != len(old) or new != expected:
        raise ValueError("relocation changed a staged payload word")
    return len(expected)
