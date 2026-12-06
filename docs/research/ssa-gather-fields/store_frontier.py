"""Compact the source-ordered memory graph without changing its set of legal issue dates."""

from collections import defaultdict


def frontier_edges(ops, traces):
    edges = {}
    for trace in traces:
        # Reads observe the entering memory. Stores commit in original STORE slot order.
        order = sorted(trace, key=lambda i: (ops[i].cycle, bool(trace[i][1]), i))
        last_store = {}
        readers = defaultdict(set)
        for idx in order:
            read_words, write_words = trace[idx]
            if read_words and write_words:
                raise ValueError("expected a separate load or store slot")
            for word in read_words:
                if word in last_store:
                    edges[last_store[word], idx] = 1
                readers[word].add(idx)
            for word in write_words:
                if word in last_store:
                    edges[last_store[word], idx] = 0
                for reader in readers.pop(word, ()):
                    edges[reader, idx] = 0
                last_store[word] = idx
    return edges


def verify_frontier(ops, frontier, dense):
    """Prove both implications including strict delays. Do not use solver presolve as an oracle."""
    if any(dense.get(edge) != lag for edge, lag in frontier.items()):
        raise ValueError("compact memory graph introduced a constraint")
    nodes = {i for edge in dense for i in edge}
    order = sorted(nodes, key=lambda i: (ops[i].cycle, ops[i].engine == "store", i))
    position = {i: k for k, i in enumerate(order)}
    preds = defaultdict(list)
    for (a, b), lag in frontier.items():
        if position[a] >= position[b] or lag not in (0, 1):
            raise ValueError("invalid memory precedence order or distance")
        preds[b].append((a, lag))
    # For each node cache which predecessors reach it, and which reach it with
    # at least one tick of delay. These two relations suffice for the dense graph.
    reaches = {}
    strict = {}
    for b in order:
        weak_bits = strict_bits = 0
        for a, lag in preds[b]:
            upstream = reaches[a] | (1 << position[a])
            weak_bits |= upstream
            strict_bits |= upstream if lag else strict[a]
        reaches[b], strict[b] = weak_bits, strict_bits
    for (a, b), lag in dense.items():
        implied = strict[b] if lag else reaches[b]
        if not implied & (1 << position[a]):
            raise ValueError(f"missing implied memory delay {a} -> {b} at {lag}")
