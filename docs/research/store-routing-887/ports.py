"""Identify the exact value and two predicates of each observed bank reload lane."""

from itertools import product
from collections import defaultdict

from observers import VLEN, static, prove, require


def port_inputs(graph, reads, stores):
    owners, other, final, _ = static(graph, 7, reads, stores)
    owners8, other8, final8, _ = static(graph, 8, reads, stores)
    require(owners == owners8 and not (other or other8 or final or final8), "bank has another observer")
    uses = defaultdict(set)
    for port, writers in owners.items():
        for w in writers:
            uses[w].add(port)
    require(set(uses) == set(stores) and all(len(ps) == 1 for ps in uses.values()), "shared bank writer")

    # First collect physical word reads for the address selectors. The abstract
    # interpreter supplies exact singleton leaves on both header layouts.
    queries = defaultdict(set)

    def term(word, tick):
        src = graph.reaches(word, tick)
        require(src is not None, "uninitialized bank address")
        slot = graph.slot(src)
        if slot[0] not in ("select", "vselect"):
            queries[tick].add(word)
            return ("fixed", (tick, word))
        lane = word - slot[1]
        cond = slot[2] + lane
        return (
            "select",
            (graph.reaches(cond, src[0]), cond),
            term(slot[3] + lane, src[0]),
            term(slot[4] + lane, src[0]),
        )

    addresses = {w: term(graph.slot(w)[1], w[0]) for w in stores}
    for r in reads:
        queries[r[0]].add(graph.slot(r)[2])

    def fixed_values(header):
        table = {}

        def observe(t, scratch, memory):
            for word in queries.get(t, ()):
                xs = scratch[word].values
                require(xs is not None and len(xs) == 1, "unproved fixed selector terminal")
                table[t, word] = next(iter(xs))

        prove(graph.tape, header, observe=observe)
        return table

    fixed = [fixed_values(h) for h in (7, 8)]

    def keys(expr):
        if expr[0] == "fixed":
            return set()
        return {expr[1]} | keys(expr[2]) | keys(expr[3])

    def evaluate(expr, assignment, values):
        if expr[0] == "fixed":
            return values[expr[1]]
        return evaluate(expr[2] if assignment[expr[1]] else expr[3], assignment, values)

    projections = {}
    for (r, lane), ws in owners.items():
        predicates = sorted(set().union(*(keys(addresses[w]) for w in ws)))
        require(len(predicates) == (1 if reads[r] == 6 else 2), "unexpected predicate count")
        versions = set()
        chosen = set()
        for bits in product((False, True), repeat=len(predicates)):
            outcomes = []
            for vals in fixed:
                target = vals[r[0], graph.slot(r)[2]] + lane
                hits = [
                    w
                    for w in sorted(ws)
                    if evaluate(addresses[w], dict(zip(predicates, bits, strict=True)), vals) == target
                ]
                require(hits, "uninitialized bank case")
                outcomes.append(hits[-1])
            require(outcomes[0] == outcomes[1], "different selected writer across ABIs")
            w = outcomes[0]
            chosen.add(w)
            data = graph.slot(w)[2]
            versions.add((graph.reaches(data, w[0]), data))
        require(chosen == ws and len(versions) == len(ws), "store arms are not distinct")
        projections[r, graph.slot(r)[1] + lane] = set(predicates) | versions
    return owners, projections
