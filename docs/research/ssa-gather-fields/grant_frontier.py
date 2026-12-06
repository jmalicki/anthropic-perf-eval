"""Count how many original address groups must change under a free-lookup relaxation."""

from solver.live_work import minimum_granted_groups

from discover import Index
from packed_placement import WIDTH, require


def address_groups(index, physical, visit):
    groups = {}
    for address, positions in index.gathers.items():
        loads = [index.ops[position] for position in positions]
        labels = {(op["source_info"]["round"], op["source_info"]["group"]) for op in loads}
        if len(labels) != 1 or next(iter(labels))[0] != visit:
            continue
        group = next(iter(labels))[1]
        require(group not in groups and len(loads) == WIDTH, "unexpected address group")
        producers = set()
        for load in loads:
            ref = physical.refs[load["id"]]
            op, _, addr = physical.slot(ref)
            require(op == "vload", "expected a real packet read")
            producers.add(physical.reaches(addr, ref[0]))
        require(None not in producers, "missing address producer")
        groups[group] = producers
    return groups


def minimum_grants(physical, source, always_free, roots, visit, target_units, budget):
    """Compress unchanged live computations by the groups that still need them.

    Supports are exact only for an antichain of grantable groups. Reject any
    nesting. A computation shared by several address alternatives survives if
    any of those original alternatives is still required.
    """

    groups = address_groups(Index(source), physical, visit)
    require(groups and len(set.union(*groups.values())) == sum(map(len, groups.values())), "groups overlap")
    parents = {
        ref: {writer for w in reads if (writer := physical.reaches(w, ref[0])) is not None}
        for ref, (_, reads) in physical.effects.items()
    }
    roots = set(roots) | {ref for ref in parents if ref[1] == "store"}
    weights = {ref: WIDTH if ref[1] == "valu" else int(ref[1] == "alu") for ref in parents}
    return {
        "round": visit,
        **minimum_granted_groups(parents, roots, always_free, groups, weights, target_units, budget),
    }
