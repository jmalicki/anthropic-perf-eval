"""Offer an in-place relative layout for a closed family of existing packet records."""

from collections import Counter, defaultdict
from functools import cache
from pathlib import Path
from tempfile import TemporaryDirectory

from .providers import Port
from .record_layouts import LayoutCandidate, _visited_accesses, _work, build_problem, verify_shape
from .record_region import place_relative_records


def _reg(src):
    value = src.get("VReg")
    return (value["id"], value["width"]) if value else None


def inventory(graph, *, with_fields=False, ordinal_table=None, stored_child=False, aligned_setup=True):
    """Recover actual setup/output store addresses and cursor uses from typed operands."""
    ops = graph["ssa_ops"]
    by_id = {o["id"]: o for o in ops}
    lanes = {int(key): tuple(value) for key, value in graph["vector_group_lanes"].items()}
    definitions, owners = {}, {}
    uses, reads = defaultdict(set), defaultdict(list)

    def parts(reg):
        if reg and reg[1] == "vector":
            return (reg, *((i, "scalar") for i in lanes.get(reg[0], ())))
        return (reg,)

    for op in ops:
        if dest := op.get("dest"):
            reg = (int(dest[1:-2]), {"s": "scalar", "v": "vector"}[dest[-1]])
            definitions[reg] = op
            if reg[1] == "vector":
                for lane, part in enumerate(parts(reg)[1:]):
                    if part in owners:
                        raise ValueError("ambiguous scalar lane owner")
                    owners[part] = (op, lane)
        for src in op["srcs"]:
            for part in parts(_reg(src)):
                uses[part].add(op["id"])
        r = op.get("region") or {}
        if op["opcode"] == "vload" and r.get("kind", "").startswith("tree_access:") and r.get("group") is not None:
            reads[r["round"], r["depth"], r["group"]].append(op)

    def argument(src):
        return address(_reg(src)) if "VReg" in src else (None, src["Imm"] % (1 << 32))

    @cache
    def address(reg):
        # Native argument register zero is the constant zero. Resolve both
        # scalar header reads and scalar lanes of the coalesced header VLOAD.
        if reg == (0, "scalar"):
            return (None, 0)
        op = definitions.get(reg)
        if not op:
            parent, lane = owners.get(reg, (None, None))
            if parent and parent["opcode"] == "vload" and argument(parent["srcs"][0]) == (None, 0):
                return (lane, 0)
            return None
        xs = op["srcs"]
        if op["opcode"] in ("const", "const_choice"):
            return argument(xs[0])
        if op["opcode"] == "load":
            x = argument(xs[0])
            return (x[1], 0) if x and x[0] is None else None
        if op["opcode"] == "vbroadcast":
            return argument(xs[0])
        if op["opcode"] in ("==", "<<", "-"):
            x, y = (argument(v) for v in xs)
            if op["opcode"] == "-" and x and y and y[0] is None:
                difference = (x[1] - y[1]) % (1 << 32)
                return (x[0], difference)
            if x and y and x[0] is None and y[0] is None:
                if op["opcode"] == "==":
                    return (None, int(x[1] == y[1]))
                return (None, (x[1] << y[1]) % (1 << 32)) if 0 <= y[1] < 32 else None
        if op["opcode"] in ("+", "add_imm"):
            x, y = (argument(v) for v in xs)
            if x and y and (x[0] is None or y[0] is None):
                return (y[0] if x[0] is None else x[0], (x[1] + y[1]) % (1 << 32))
        return None

    @cache
    def field(reg):
        op = definitions.get(reg)
        if op and op["opcode"] == "^":
            fields = [field(_reg(src)) for src in op["srcs"]]
            return ("xor", *sorted(fields, key=repr))
        if op and op["opcode"] in ("const_choice", "const"):
            return ("constant", op["srcs"][0]["Imm"])
        if stored_child and op and (pointer := address(reg)) and pointer[0] == 4:
            return ("pointer", *pointer)
        parent, lane = owners.get(reg, (None, None))
        if not op and parent and parent["opcode"] == "vload":
            base = address(_reg(parent["srcs"][0]))
            if base and base[0] == 4:
                return ("tree", base[1] + lane)
        raise ValueError("setup field is not a supported tree or masked tree word")

    payload = {}
    stores = defaultdict(list)
    writers, static_reads, other_reads = {}, {}, []
    for op in ops:
        if stored_child and op["engine"] == "load":
            opcode = op["opcode"]
            if opcode in ("const", "const_choice"):
                continue
            if opcode not in ("load", "vload"):
                raise ValueError(f"unclassified load-engine operation: {opcode}")
            origin = argument(op["srcs"][0])
            if origin is not None:
                static_reads[op["id"]] = (*origin, 8 if opcode == "vload" else 1)
            else:
                other_reads.append(op)
        if op["engine"] != "store":
            continue
        phase = (op.get("source_info") or {}).get("phase")
        if op["opcode"] != "vstore" or phase not in ("load_data", "store_data"):
            raise ValueError("unclassified memory writer")
        target = address(_reg(op["srcs"][0]))
        allowed = (4, 5) if stored_child and phase == "load_data" else ({"load_data": 5, "store_data": 6}[phase],)
        require_aligned = phase != "load_data" or aligned_setup
        if (
            not target
            or target[0] not in allowed
            or target[1] < 0
            or (require_aligned and target[0] != 4 and target[1] % 8)
        ):
            raise ValueError("unproved packet writer base or alignment")
        store_key = (phase, target[0]) if stored_child else phase
        stores[store_key].append(target[1])
        writers[op["id"]] = target
        if with_fields and phase == "load_data":
            source = _reg(op["srcs"][1])
            if not source or source[1] != "vector" or len(lanes.get(source[0], ())) != 8:
                raise ValueError("setup STORE has no complete payload")
            for lane, scalar in enumerate(lanes[source[0]]):
                key = (target[0], target[1] + lane) if stored_child else target[1] + lane
                if key in payload:
                    raise ValueError("more than one setup writer for a physical field")
                payload[key] = field((scalar, "scalar"))

    cursors = {}
    for site, pack in reads.items():
        if len(pack) != 8:
            continue
        parents = {tuple(op["dep_ids"]) for op in pack}
        if len(parents) != 1 or len(next(iter(parents))) != 1:
            continue
        parent = by_id[next(iter(parents))[0]]
        dest = parent.get("dest") or ""
        if not dest.endswith("_v"):
            continue
        reg = (int(dest[1:-2]), "vector")
        ordered = tuple(op["srcs"] for op in pack)
        expected = tuple([{"VReg": {"id": i, "width": "scalar"}}] for i in lanes.get(reg[0], ()))
        if len(expected) == 8 and len(set(lanes[reg[0]])) == 8 and ordered == expected:
            cursors[site] = reg
            if ordinal_table and site[1] == ordinal_table["depth"]:
                width = len(ordinal_table["fields"])
                bias = ordinal_table["offset"] + width * ((1 << site[1]) - 1)
                operands = parent["srcs"]
                if parent["opcode"] != "multiply_add" or len(operands) != 3:
                    raise ValueError("recovered ordinal must feed a native affine gather")
                previous = definitions.get(_reg(operands[0]), {}).get("region") or {}
                if (
                    previous.get("kind") != "index_step"
                    or previous.get("round") != site[0] - 1
                    or previous.get("group") != site[2]
                    or argument(operands[1]) != (None, (-width) % (1 << 32))
                    or argument(operands[2]) != (5, bias)
                ):
                    raise ValueError("successor pointer is not the mirrored ordinal of its original record")

    pure = {"+", "-", "|", "*", "^", "&", ">>", "<<", "multiply_add", "vselect", "select_choice", "vbroadcast"}
    edges = {}
    cursor_sites = {reg: site for site, reg in cursors.items()}
    if len(cursor_sites) != len(cursors):
        raise ValueError("shared gather pointer has ambiguous visit")
    for site, root in cursors.items():
        own = {op["id"] for op in reads[site]}
        targets, observers, seen = set(), set(), set()
        pending = [root]
        while pending:
            reg = pending.pop()
            if reg in seen:
                continue
            seen.add(reg)
            if reg != root and reg in cursor_sites:
                targets.add(cursor_sites[reg])
                continue
            for op_id in set().union(*(uses[part] for part in parts(reg))) - own:
                op = by_id[op_id]
                dest = op.get("dest") or ""
                if dest and op["opcode"] in pure:
                    pending.append((int(dest[1:-2]), {"s": "scalar", "v": "vector"}[dest[-1]]))
                else:
                    observers.add(op_id)
        edges[site] = targets, observers
    if stored_child:
        return (
            dict(stores),
            edges,
            payload,
            (by_id, lanes, definitions, uses, reads, cursors, address, writers, static_reads, other_reads),
        )
    return (dict(stores), edges, payload) if with_fields else (dict(stores), edges)


def derive(graph, options):
    records = options.get("packet_records") or []
    if len(records) < 3 or graph["run_options"].get("packet_records") != records:
        raise ValueError("expected a connected native record lease")
    if options.get("index_form") != "mirrored" or options.get("values_only") is not True:
        raise ValueError("ordinal recovery requires retained mirrored index")
    allowed = {"depth", "offset", "fields", "lease_values"}
    if any(set(r) - allowed or sorted(r["fields"]) != [0, 1, 2] for r in records):
        raise ValueError("unsupported existing record encoding")
    parent, child, successor = records[:3]
    if parent.get("lease_values") or child.get("lease_values"):
        raise ValueError("rewritten fields must reside in the owned index array")
    cursor = 0
    for record in records:
        if record["offset"] != cursor:
            raise ValueError("existing records must be dense and disjoint")
        cursor += len(record["fields"]) << record["depth"]
    p, c, s = (r["depth"] for r in records[:3])
    if c != p + 2 or s != c + 2:
        raise ValueError("expected four-child record levels")
    batch = graph["run_options"]["batch_size"]
    region = place_relative_records(1 << p, 3, 3, batch)
    if not region or region.band * 5 != successor["offset"]:
        raise ValueError("relocation changes the owned STORE blocks")
    verify_shape(graph, records)
    stores, edges = inventory(graph)
    if Counter(stores.get("load_data", ())) != Counter(range(0, cursor, 8)) or Counter(
        stores.get("store_data", ())
    ) != Counter(range(0, batch, 8)):
        raise ValueError("native STORE ownership differs from declared packet frame")
    groups = batch // 8
    expected = {
        (rnd, depth, group)
        for rnd, depth in _visited_accesses(graph)
        if depth in (p, c, s) and rnd + 1 < graph["run_options"]["rounds"]
        for group in range(groups)
    }
    if {site for site in edges if site[1] in (p, c, s)} != expected:
        raise ValueError("a declared gather lacks a complete ordered scalar address pack")
    changed, incoming, form_sites = set(), set(), set()
    for (rnd, depth, group), (targets, observers) in edges.items():
        if depth not in (p, c):
            continue
        form_sites.add(f"r{rnd}.g{group}")
        if observers or any(d != depth + 2 or g != group or r != rnd + 2 for r, d, g in targets):
            raise ValueError("leased pointer escapes the dependent gather family")
        changed.update(r for r, _, _ in targets)
        incoming.update(targets)
    for depth in (c, s):
        sites = {site for site in edges if site[1] == depth}
        if (
            not sites
            or sites - incoming
            or any(sum(site[0] == r for site in sites) != groups for r in {v[0] for v in sites})
        ):
            raise ValueError("incomplete native cursor chain")
    reuse = options.get("packet_address_reuse_prefix") or []
    if any(r >= len(reuse) or reuse[r] != groups for r in changed):
        raise ValueError("source does not carry the full selected cursor cohort")
    forms = options.get("address_forms") or {}
    if set(forms) - form_sites:
        raise ValueError("an unrelated source address choice cannot be rebound")
    replacements = [
        parent | {"offset": region.origin, "stride": region.stride},
        child
        | {
            "offset": 0,
            "bilinear": {"strides": list(region.steps), "source_offset": region.origin, "source_stride": region.stride},
        },
        *records[2:],
    ]
    updates = {
        "address_forms": None,
        "packet_address_reuse_prefix": [0 if i in changed else v for i, v in enumerate(reuse)],
        "packet_address_full_bias_sites": [
            site for site in options.get("packet_address_full_bias_sites") or [] if site[0] not in changed
        ],
    }
    return replacements, updates, edges


def verify_replacement(graph, records, before):
    verify_shape(graph, records)
    stores, after = inventory(graph, ordinal_table=records[2])
    if set(before) != set(after):
        raise ValueError("replacement changed the set of native gather cursors")
    depth = records[1]["depth"]
    for site, (targets, observers) in before.items():
        expected = (set(), set()) if site[1] == depth else (targets, observers)
        # Unrelated external readers can be renumbered on re-emission.
        actual_targets, actual_observers = after[site]
        if actual_targets != expected[0] or bool(actual_observers) != bool(expected[1]):
            raise ValueError("replacement lost a downstream cursor or exposes a changed coordinate")
    return stores


def verify_payload(original, candidate, records, region):
    """Compare every STORE lane symbolically, in logical parent/child order."""
    _, _, old = inventory(original, with_fields=True)
    _, _, new = inventory(candidate, with_fields=True)
    if old.keys() != new.keys():
        raise ValueError("replacement changed setup STORE extent")
    parent, child, successor = records[:3]
    mapping = {i: i for i in old if i >= successor["offset"]}
    for row in range(region.rows):
        for lane in range(3):
            mapping[parent["offset"] + 3 * row + lane] = region.parent(row) + lane
            for digit in range(4):
                old_word = child["offset"] + 3 * (4 * row + digit) + lane
                # Mirrored child digits complement the increasing tree ordinal.
                mapping[old_word] = region.child(row, 1 - digit // 2, 1 - digit % 2) + lane
    if set(mapping) != set(old) or set(mapping.values()) != set(new):
        raise ValueError("record word mapping is not a bijection")
    if any(old[src] != new[dest] for src, dest in mapping.items()):
        raise ValueError("relocated STORE writes a different symbolic tree field")


def propose_existing(graph, options):
    from scheduler_rs import ScratchBudgetExceeded
    from kernel_build_args import build_kernel_with_args
    import json

    from .stored_child_records import has_stored_child, prepare, verify

    anchored = has_stored_child(options.get("packet_records") or [])
    if anchored:
        replacement, overrides, facts = prepare(graph, options)
    else:
        replacement, overrides, facts = derive(graph, options)
    original = options["packet_records"]
    with TemporaryDirectory(prefix="ape-leased-record-") as tmp:
        path = Path(tmp) / "candidate.json"
        try:
            _, stats = build_kernel_with_args(
                **(options | overrides | {"packet_records": replacement, "output_json": str(path), "verbose": False})
            )
        except ScratchBudgetExceeded as exc:
            raise ValueError("relative record candidate exceeds scratch") from exc
        if stats.get("budget_exceeded"):
            raise ValueError("relative record candidate exceeds scratch")
        candidate = json.loads(path.read_bytes())
    if anchored:
        scope = verify(graph, candidate, original, replacement, facts)
    else:
        region = place_relative_records(1 << original[0]["depth"], 3, 3, graph["run_options"]["batch_size"])
        verify_payload(graph, candidate, original, region)
        writers = verify_replacement(candidate, replacement, facts)
        old, _ = inventory(graph)
        if {phase: sorted(v) for phase, v in writers.items()} != {phase: sorted(v) for phase, v in old.items()}:
            raise ValueError("replacement changed the writer frame")
        scope = {"owned_store_packs": original[2]["offset"] // 8, "gather_cursors": len(facts)}
    port = (Port("leased-record-readers", "native-u32-gathers"),)
    baseline = LayoutCandidate("existing", tuple(original), port, _work(graph["ssa_ops"]))
    relative = LayoutCandidate(
        "relative/stored-child" if anchored else "relative/reindexed",
        tuple(replacement),
        port,
        _work(candidate["ssa_ops"]),
    )
    recipes = {
        baseline.name: {"packet_records": original},
        relative.name: {"packet_records": replacement, "overrides": overrides},
    }
    return (
        build_problem(baseline, [relative]),
        recipes,
        scope,
    )
