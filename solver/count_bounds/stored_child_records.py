"""Repack one linear parent/child lease with its existing stored Tree pointer."""

from collections import Counter, defaultdict
from collections.abc import Callable
from dataclasses import dataclass

from .record_layouts import _visited_accesses, verify_shape
from .record_region import place_relative_records


PACK = 8
MASK = (1 << 32) - 1


def has_stored_child(records):
    return len(records) >= 3 and bool(records[1].get("anchor"))


@dataclass
class NativeLease:
    stores: dict
    edges: dict
    payload: dict
    ops: dict
    lanes: dict
    definitions: dict
    uses: dict
    reads: dict
    cursors: dict
    address: Callable
    writers: dict
    fixed_reads: dict
    dynamic_reads: list
    run_options: dict
    last_hash: dict
    lane_positions: dict

    @classmethod
    def read(cls, source):
        from .leased_records import inventory

        stores, edges, payload, access = inventory(source, stored_child=True, with_fields=True)
        last_hash = {
            (region.get("round"), region.get("group")): op["id"]
            for op in source["ssa_ops"]
            if (region := op.get("region") or {}).get("kind") == "hash" and op.get("dest")
        }
        lane_positions = defaultdict(set)
        for group in source["vector_group_lanes"].values():
            for lane, scalar in enumerate(group):
                lane_positions[scalar, "scalar"].add(lane)
        return cls(stores, edges, payload, *access, source["run_options"], last_hash, lane_positions)

    def pack(self, site):
        return self.definitions[self.cursors[site]]

    def path_bit(self, value, round_, group):
        bit = self.definitions.get(value, {})
        tag = bit.get("region") or {}
        if bit.get("opcode") != "&" or (tag.get("kind"), tag.get("round"), tag.get("group")) != (
            "index_step",
            round_,
            group,
        ):
            return False
        raw, mask = map(reg, bit["srcs"])
        return self.signed(mask) == 1 and self.definitions.get(raw, {}).get("id") == self.last_hash.get(
            (round_, group), -1
        )

    def signed(self, value):
        fact = self.address(value)
        if not fact or fact[0] is not None:
            raise ValueError("lookup step is not a uniform constant")
        value = fact[1] & MASK
        return value - (1 << 32) if value >> 31 else value


def reg(src):
    operand = src.get("VReg")
    return (operand["id"], operand["width"]) if operand else None


def width(table):
    return table.get("stride", max(len(table["fields"]), table.get("anchor", {}).get("field", -1) + 1))


def check_records(records, opts, graph):
    if len(records) != 3 or opts.get("index_form") != "mirrored" or opts.get("values_only") is not True:
        raise ValueError("stored-child replacement needs three native mirrored records and values-only output")
    parent, child, target = records
    anchor = child.get("anchor") or {}
    if (
        child["depth"] != parent["depth"] + 2
        or target["depth"] != child["depth"] + 2
        or anchor.get("target_depth") != target["depth"]
        or anchor.get("field") != 3
        or set(anchor) - {"field", "target_depth", "half_anchors", "chain_setup_offsets", "per_descendant"}
        or anchor.get("half_anchors")
        or anchor.get("per_descendant")
    ):
        raise ValueError("replacement expects one existing rightmost child pointer")
    common = {"depth", "offset", "fields", "lease_values"}
    if (
        any(sorted(table["fields"]) != [0, 1, 2] or table.get("lease_values") for table in records)
        or set(parent) - common
        or set(child) - (common | {"anchor", "stride"})
        or set(target) - (common | {"lookup", "tree_resident", "digit_flow"})
        or target.get("lookup") != "anchor"
        or target.get("digit_flow")
        or type(target.get("tree_resident")) is not int
        or target["tree_resident"] < 0
        or target["offset"] != 0
        or parent["offset"] != 0
        or child["offset"] != (1 << parent["depth"]) * width(parent)
        or width(child) != 4
    ):
        raise ValueError("unsupported stored-child lease or Tree origin")
    contract = graph["run_options"].get("memory_contract") or {}
    if contract.get("regions", {}).get("tree", {}).get("final") != "may-overwrite":
        raise ValueError("Tree-resident table needs the existing writable Tree contract")


def relevant_sites(graph, records):
    groups = graph["run_options"]["batch_size"] // PACK
    depths = {table["depth"] for table in records}
    return {
        (rnd, depth, group)
        for rnd, depth in _visited_accesses(graph)
        if depth in depths and rnd + 1 < graph["run_options"]["rounds"]
        for group in range(groups)
    }


def footprint(facts, records, index_end, batch, height):
    target = records[2]
    tree_begin = target["tree_resident"]
    tree_extent = (1 << (height + 1)) - 1
    if facts.run_options.get("n_nodes") != tree_extent or PACK + tree_extent + 2 * batch > MASK + 1:
        raise ValueError("cannot prove u32 region bounds for the benchmark headers")
    # Header words 4–6 point to consecutive Tree, Indices and Values
    # regions under both the seven- and eight-word layouts.
    region_lengths = {4: tree_extent, 5: batch, 6: batch}
    stored = (1 << target["depth"]) * width(target)
    full_write = (stored + 7) // 8 * 8
    if (
        index_end > batch
        or index_end % PACK
        or tree_begin + full_write > tree_extent
        or tree_begin + stored - width(target) + PACK > tree_extent
    ):
        raise ValueError("stored-child full physical width escapes its lease")
    expected = {
        ("load_data", 5): range(0, index_end, PACK),
        ("load_data", 4): range(tree_begin, tree_begin + full_write, PACK),
        ("store_data", 6): range(0, batch, PACK),
    }
    if {k: Counter(v) for k, v in expected.items()} != {k: Counter(v) for k, v in facts.stores.items()}:
        raise ValueError("native writer frame differs from the stored-child lease")
    for read, (base, start, words) in facts.fixed_reads.items():
        if base is not None and (base not in region_lengths or not 0 <= start <= region_lengths[base] - words):
            raise ValueError("fixed read crosses the proved header-relative region")
        if base == 5 and start < index_end and start + words > 0:
            raise ValueError("startup read observes the repacked index lease")
        if base is None:
            # The native entry read spans [0, 8). On the shorter ABI it
            # also reads Tree[0], so check that overlap as a Tree input.
            if start < 0 or start + words > PACK:
                raise ValueError("absolute read is outside the proved entry header window")
            tree_starts = (start - 7, start - 8)
        elif base == 4:
            tree_starts = (start,)
        else:
            tree_starts = ()
        for writer, (region, at) in facts.writers.items():
            if region == 4 and any(at < loc + words and loc < at + PACK for loc in tree_starts):
                producer, store = facts.ops[read], facts.ops[writer]
                if producer["cycle"] < 0 or store["cycle"] <= producer["cycle"]:
                    raise ValueError("a Tree setup read does not precede its overwriting STORE")
    dynamic = {}
    for op in facts.dynamic_reads:
        props = op.get("region") or {}
        site = (props.get("round"), props.get("depth"), props.get("group"))
        if site not in facts.cursors or op not in facts.reads[site]:
            raise ValueError("an unclassified LOAD might observe the repacked lease")
        relevant = {
            facts.writers[edge["source"]][0]
            for edge in op.get("mem_deps", ())
            if edge["kind"] == "raw" and edge["source"] in facts.writers
        }
        expected_region = (
            {5}
            if site[1] in (records[0]["depth"], records[1]["depth"])
            else {4}
            if site[1] == target["depth"]
            else set()
        )
        if relevant != expected_region:
            raise ValueError("gather reads a different setup region")
        dynamic[site] = dynamic.get(site, 0) + 1
    return dynamic


def verify_xor_lane(facts, scalar, users, site, lane):
    if len(users) != 1:
        raise ValueError("packet value lacks one canonical scalar XOR reader")
    op = facts.ops[next(iter(users))]
    props = op.get("region") or {}
    result = op.get("dest") or ""
    if (
        op["opcode"] != "^"
        or not result.endswith("_s")
        or (props.get("round"), props.get("depth"), props.get("group")) != site
        or [reg(src) for src in op["srcs"]].count(scalar) != 1
        or facts.lane_positions.get((int(result[1:-2]), "scalar")) != {lane}
    ):
        raise ValueError("packet XOR reader does not preserve the observed lane")


def verify_selector_users(facts, selector_id, parity, site):
    selector = facts.ops[selector_id]
    vector = int(selector["dest"][1:-2])
    if facts.uses[vector, "vector"] or len(facts.lanes.get(vector, ())) != PACK:
        raise ValueError("packet selector result has unproved whole-vector or partial consumers")
    for lane, scalar in enumerate(facts.lanes[vector]):
        value = (scalar, "scalar")
        users = facts.uses[value]
        if lane % 2 == parity:
            verify_xor_lane(facts, value, users, (site[0] + 1, site[1] + 1, site[2]), lane)
        elif users:
            raise ValueError("packet selector has an observer of its unused parity")


def fields_read(facts, site, expected, fields):
    node, *children = fields
    children = tuple(children)
    reads = facts.reads[site]
    packets = [(int(load["dest"][1:-2]), "vector") for load in reads]
    checked_selectors = set()
    for lane, loaded in enumerate(packets):
        observed = set()
        for op_id in facts.uses[loaded]:
            op = facts.ops[op_id]
            srcs = op["srcs"]
            selector = srcs[-1].get("Imm") if len(srcs) == 6 else None
            if op["opcode"] != "demanded_packet_select" or not isinstance(selector, int) or selector not in range(4):
                raise ValueError("whole-packet reader has no proved field demand")
            parity = selector % 2
            order = [reg(src) for src in srcs[1:5]]
            region = op.get("region") or {}
            if order != packets[parity::2] or loaded not in order:
                raise ValueError("packet selector does not preserve ordered parity lanes")
            fields = (6, 7) if selector >= 2 else (0, 1)
            if fields != children or (region.get("round"), region.get("depth"), region.get("group")) != (
                site[0] + 1,
                site[1] + 1,
                site[2],
            ):
                raise ValueError("packet selector reads another child field or visit")
            if not facts.path_bit(reg(srcs[0]), site[0], site[2]):
                raise ValueError("packet selector does not use the producing site's path bit")
            if op_id not in checked_selectors:
                verify_selector_users(facts, op_id, parity, site)
                checked_selectors.add(op_id)
            observed.update(fields)
        group = facts.lanes.get(loaded[0], ())
        if len(group) != PACK:
            raise ValueError("incomplete gather payload")
        for field, slot in enumerate(group):
            # A scalar may also be used implicitly by an assembled result.
            # Ignore only the recognized vector reader covered above.
            value = (slot, "scalar")
            uses = facts.uses[value] - facts.uses[loaded]
            if field == node:
                verify_xor_lane(facts, value, uses, site, lane)
            if uses:
                observed.add(field)
        if observed != expected:
            raise ValueError("a gather reads different fields from the declared payload")


def anchor_steps(facts, site, stride):
    top = facts.pack(site)
    if top["opcode"] != "multiply_add":
        raise ValueError("stored child lookup is missing its final FMA")
    digit, negative, _ = map(reg, top["srcs"])
    form = facts.definitions.get(digit, {})
    if facts.signed(negative) != -stride or form.get("opcode") != "multiply_add":
        raise ValueError("stored child lookup has a different digit scale")
    hi, two, lo = map(reg, form["srcs"])
    if facts.signed(two) != 2:
        raise ValueError("stored child digit does not combine two path bits")
    if not all(facts.path_bit(operand, rnd, site[2]) for operand, rnd in ((hi, site[0] - 2), (lo, site[0] - 1))):
        raise ValueError("stored child digit reads another path")


def same_outgoing(old, new, site, outgoing):
    if outgoing not in old.cursors or outgoing not in new.cursors:
        raise ValueError("stored child did not retain the outgoing two-level carry")

    def shape(facts):
        root = facts.cursors[site]

        def visit(value):
            if value == root:
                return ("source",)
            if info := facts.address(value):
                return ("uniform", info[0], info[1] & MASK)
            node = facts.definitions.get(value)
            region = (node or {}).get("region") or {}
            tag = (region.get("kind"), region.get("round"), region.get("group"))
            if (
                node is not None
                and node["opcode"] == "&"
                and tag[0] == "index_step"
                and tag[2] == site[2]
                and site[0] <= tag[1] < outgoing[0]
            ):
                if not facts.path_bit(value, tag[1], site[2]):
                    raise ValueError("outgoing carry lost its path operand")
                return ("bit", tag[1])
            if not node or node["opcode"] not in {"multiply_add", "vselect", "vbroadcast", "+", "-", "*"}:
                raise ValueError("unproved outgoing cursor dependency")
            return (node["opcode"], *(visit(reg(arg)) for arg in node["srcs"]))

        result = visit(facts.cursors[outgoing])

        def uses_source(expr):
            return expr == ("source",) or any(uses_source(term) for term in expr[1:] if isinstance(term, tuple))

        if not uses_source(result):
            raise ValueError("downstream gather no longer uses the Tree cursor")
        return result

    if shape(old) != shape(new):
        raise ValueError("the outgoing Tree carry changed")


def verify_raw_chain(old, new, root, raw_sites):
    expected_head = (root[0] + 2, root[1] + 2, root[2])
    if old.edges[root][0] != {expected_head}:
        raise ValueError("stored Tree cursor lacks its outgoing carry")
    frontier = [root]
    covered = set()
    while frontier:
        site = frontier.pop()
        targets, observers = old.edges[site]
        if observers or new.edges[site] != (targets, set()):
            raise ValueError("repacked layout changed an outgoing carry consumer")
        for target in targets:
            if target not in raw_sites or target[0] <= site[0] or target[2] != site[2]:
                raise ValueError("outgoing Tree cursor has an unproved observer")
            same_outgoing(old, new, site, target)
            if target not in covered:
                covered.add(target)
                frontier.append(target)
    return covered


def check_pointer_fields(facts, tables, region=None):
    parent, child, target = tables
    for row in range(1 << child["depth"]):
        if region is None:
            position = child["offset"] + width(child) * row
        else:
            parent_row, digit = divmod(row, 4)
            position = region.child(parent_row, 1 - digit // 2, 1 - digit % 2)
        wanted = ("pointer", 4, target["tree_resident"] + width(target) * (4 * row + 3))
        if facts.payload.get((5, position + child["anchor"]["field"])) != wanted:
            raise ValueError("stored field does not name the rightmost child at the declared Tree origin")


def demanded_fields(facts, sites, records):
    from scripts.emission_record_choices import verify_lookup_edges

    # The adapter checks that the actual pack FMA consumes field 3 from
    # each of the eight different prior load results.
    verify_lookup_edges(
        {
            "ssa_ops": list(facts.ops.values()),
            "vector_group_lanes": {str(k): v for k, v in facts.lanes.items()},
            "run_options": facts.run_options,
        },
        records,
    )
    by_depth = {t["depth"]: t for t in records}
    for site in sites:
        table = by_depth[site[1]]
        observed = set(table["fields"])
        if table.get("anchor"):
            observed.add(table["anchor"]["field"])
        fields_read(facts, site, observed, table["fields"])
        if table.get("lookup") == "anchor":
            anchor_steps(facts, site, width(table))


def compare_parent(old, new, site, initial, replacement):
    old_pack, new_pack = old.pack(site), new.pack(site)
    if old_pack["opcode"] != "multiply_add" or new_pack["opcode"] != "multiply_add":
        raise ValueError("parent cursor does not have a native affine pack")
    oa, ob, oc = map(reg, old_pack["srcs"])
    na, nb, nc = map(reg, new_pack["srcs"])
    if old.signed(ob) != -width(initial) or new.signed(nb) != -width(replacement):
        raise ValueError("parent pack stride differs from its record spacing")

    def local_shape(facts, value):
        uniform = facts.address(value)
        if uniform is not None:
            return uniform[0], uniform[1] & MASK
        op = facts.definitions.get(value, {})
        r = op.get("region") or {}
        round_ = r.get("round")
        if r.get("kind") == "hash" and r.get("group") == site[2] and round_ == site[0] - 1:
            return ("hash", round_)
        if r.get("kind") == "index_step" and r.get("group") == site[2] and round_ < site[0]:
            return ("index", round_, op["opcode"])
        if op.get("opcode") not in {"&", "*", "+", "-", "multiply_add", "vselect", "vbroadcast"}:
            raise ValueError("parent cursor has an unproved ordinal")
        return (op["opcode"], *(local_shape(facts, reg(src)) for src in op["srcs"]))

    if local_shape(old, oa) != local_shape(new, na):
        raise ValueError("parent address lost the original ordinal")

    def shift_base(src, dst):
        a, b = old.address(src), new.address(dst)
        if a is not None or b is not None:
            if not a or not b or a[0] != 5 or b[0] != 5:
                return False
            rows, remainder = divmod(a[1] - initial["offset"], width(initial))
            return remainder == 0 and b[1] == replacement["offset"] + rows * width(replacement)
        left = old.definitions.get(src, {})
        right = new.definitions.get(dst, {})
        if left.get("opcode") != "vselect" or right.get("opcode") != "vselect":
            return False
        flag, high, low = map(reg, left["srcs"])
        new_flag, new_high, new_low = map(reg, right["srcs"])
        return (
            local_shape(old, flag) == local_shape(new, new_flag)
            and shift_base(high, new_high)
            and shift_base(low, new_low)
        )

    if not shift_base(oc, nc):
        raise ValueError("parent pack is not rebased to the new index geometry")


def check_signed_parent(facts, site, region):
    top = facts.pack(site)
    parent = (site[0] - 2, site[1] - 2, site[2])
    if top["opcode"] != "multiply_add" or reg(top["srcs"][2]) != facts.cursors.get(parent):
        raise ValueError("signed child does not carry the parent record cursor")
    scale, signed, _ = map(reg, top["srcs"])
    step = facts.definitions.get(scale, {})
    if (
        step.get("opcode") not in ("select_choice", "vselect")
        or [facts.signed(reg(arg)) for arg in step["srcs"][1:]] != list(region.steps[::-1])
        or not facts.path_bit(reg(step["srcs"][0]), site[0] - 2, site[2])
    ):
        raise ValueError("signed child selects a different step or path bit")
    sign = facts.definitions.get(signed, {})
    if sign.get("opcode") != "|":
        raise ValueError("signed child factor is missing")
    raw, mask = map(reg, sign["srcs"])
    if facts.signed(mask) != -2 or facts.definitions.get(raw, {}).get("id") != facts.last_hash.get(
        (site[0] - 1, site[2]), -1
    ):
        raise ValueError("signed child factor does not use the prior lazy hash parity")


def prepare(graph, options):
    records = options.get("packet_records") or []
    limits = graph["run_options"]
    if limits.get("packet_records") != records:
        raise ValueError("source graph names a different record lease")
    check_records(records, options, graph)
    batch = limits["batch_size"]
    parent, child, target = records
    region = place_relative_records(1 << parent["depth"], width(parent), width(child), batch)
    if region is None:
        raise ValueError("full signed parent/child windows do not fit the existing index lease")
    sites = relevant_sites(graph, records)
    old = NativeLease.read(graph)
    if sites != {site for site in old.cursors if site[1] in {t["depth"] for t in records}}:
        raise ValueError("stored-child family has an incomplete ordered gather pack")
    old_end = child["offset"] + (1 << child["depth"]) * width(child)
    footprint(old, records, old_end, batch, limits["forest_height"])
    verify_shape(graph, records)
    check_pointer_fields(old, records)
    demanded_fields(old, sites, records)

    reuse = options.get("packet_address_reuse_prefix") or []
    replaced = {r for r, d, _ in sites if d == child["depth"]}
    if any(r >= len(reuse) or reuse[r] != batch // PACK for r in replaced):
        raise ValueError("source lacks the complete carried child cohort")
    for site in sites:
        targets, observers = old.edges[site]
        if observers:
            raise ValueError("stored-child cursor escapes the native gather family")
        if site[1] != target["depth"] and any(t != (site[0] + 2, site[1] + 2, site[2]) for t in targets):
            raise ValueError("stored-child cursor has an unrelated consumer")
        if site[1] == parent["depth"]:
            expected = (site[0] + 2, child["depth"], site[2])
            if expected in sites and targets != {expected}:
                raise ValueError("source parent cursor lacks its original carried child")
        if site[1] == child["depth"] and targets:
            raise ValueError("child address still escapes despite its stored pointer")
        if site[1] == target["depth"] and targets != {(site[0] + 2, site[1] + 2, site[2])}:
            raise ValueError("stored Tree cursor lacks its unchanged outgoing carry")

    replacement = [
        parent | {"offset": region.origin, "stride": region.stride},
        child
        | {
            "offset": 0,
            "bilinear": {"strides": list(region.steps), "source_offset": region.origin, "source_stride": region.stride},
        },
        target,
    ]
    overrides = {
        "packet_address_reuse_prefix": [0 if i in replaced else n for i, n in enumerate(reuse)],
        "packet_address_full_bias_sites": [
            row for row in options.get("packet_address_full_bias_sites") or [] if row[0] not in replaced
        ],
    }
    return replacement, overrides, (old, region, sites, old_end)


def verify(source, candidate, records, replacement, facts):
    old, region, sites, old_end = facts
    limits = source["run_options"]
    if any(
        candidate["run_options"].get(key) != limits.get(key)
        for key in ("memory_contract", "n_nodes", "forest_height", "batch_size", "rounds")
    ):
        raise ValueError("replacement changed the memory contract or declared shape")
    if candidate["run_options"].get("packet_records") != replacement:
        raise ValueError("replacement uses another packet layout")
    new = NativeLease.read(candidate)
    new_end = 5 * region.band
    old_dynamic = footprint(old, records, old_end, limits["batch_size"], limits["forest_height"])
    new_dynamic = footprint(new, replacement, new_end, limits["batch_size"], limits["forest_height"])
    if old_dynamic != new_dynamic or Counter(old.fixed_reads.values()) != Counter(new.fixed_reads.values()):
        raise ValueError("replacement changed the shape of runtime or setup reads")
    if new.cursors.keys() != old.cursors.keys():
        raise ValueError("replacement changed the native access cohort")
    verify_shape(candidate, replacement)
    check_pointer_fields(new, replacement, region)
    demanded_fields(new, sites, replacement)
    if {k: v for k, v in old.payload.items() if k[0] == 4} != {k: v for k, v in new.payload.items() if k[0] == 4}:
        raise ValueError("replacement changed a Tree setup payload")
    parent, child, target = records
    mapped = {}
    for row in range(region.rows):
        for field in range(width(parent)):
            mapped[(5, row * width(parent) + field)] = (5, region.parent(row) + field)
        for digit in range(4):
            c = (5, child["offset"] + width(child) * (4 * row + digit))
            n = region.child(row, 1 - digit // 2, 1 - digit % 2)
            for field in range(width(child)):
                mapped[(5, c[1] + field)] = (5, n + field)
    if (
        len(set(mapped.values())) != len(mapped)
        or set(mapped) != {k for k in old.payload if k[0] == 5}
        or any(old.payload.get(src) != new.payload.get(dst) for src, dst in mapped.items())
    ):
        raise ValueError("relocation changed a true packet source field")
    raw_sites = set(old.cursors) - sites
    checked_raw_sites = set()
    for site in sites:
        if site[1] == parent["depth"]:
            compare_parent(old, new, site, parent, replacement[0])
            incoming = (site[0] + 2, child["depth"], site[2])
            if incoming in sites and new.edges[site] != ({incoming}, set()):
                raise ValueError("relocated parent cursor does not solely feed the signed child")
        elif site[1] == child["depth"]:
            check_signed_parent(new, site, region)
            if new.edges[site] != (set(), set()):
                raise ValueError("signed child address escaped the stored-pointer path")
        else:
            checked_raw_sites.update(verify_raw_chain(old, new, site, raw_sites))
    if checked_raw_sites != raw_sites:
        raise ValueError("not every raw gather is covered by an unchanged outgoing Tree carry")
    return {
        "owned_store_packs": old_end // PACK,
        "replacement_store_packs": new_end // PACK,
        "gather_cursors": len(new.cursors),
        "tree_origin": target["tree_resident"],
    }
