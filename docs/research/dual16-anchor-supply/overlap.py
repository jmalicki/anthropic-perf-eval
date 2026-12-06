"""Check scratch-only placement of one retained carry per D5 gather."""

from itertools import permutations


def check_layout(graph, groups):
    # Labels are load identities. Any nonzero field offsets for an item's
    # children are allowed. Only writes that leave all eight carries at their
    # original offset-zero positions are admissible.
    valid = 0
    children = 0
    for order in permutations(range(8)):
        owners = [None] * 15
        for item in order:
            owners[item : item + 8] = [item] * 8
        if owners[:8] != list(range(8)):
            continue
        valid += 1
        children = max(children, sum(min(2, owners[i + 1 : i + 8].count(i)) for i in range(8)))
    assert valid == 1 and children == 2
    rows = []
    for high, inputs in groups.items():
        end = max(ref[0] for ref, *_ in inputs)
        readers = []
        for ref, *_ in inputs:
            dst = graph.slots[ref][1]
            for w in (dst, dst + 1):
                uses = graph.edges[w, ref]
                assert uses and all(graph.slots[u][0] == "vselect" and u[0] > end for u in uses)
                readers.append(min(u[0] for u in uses))
        rows.append(
            dict(
                high=high[0],
                last_load=end,
                child_words=len(readers),
                first_child_select=min(readers),
                last_first_child_select=max(readers),
            )
        )
    return dict(
        orders=40320,
        preserving_orders=valid,
        maximum_retained_child_words=children,
        required_child_word_transfers=16 - children,
        native_groups=rows,
    )
