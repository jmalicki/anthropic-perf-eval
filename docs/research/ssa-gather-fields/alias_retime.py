"""Two-ABI overapproximate memory footprints for fixed physical retiming.

This proof assumes the documented fixed header and initially zero index array;
tree and value contents are arbitrary 32-bit words. Unknown addresses fail closed.
"""

from collections import defaultdict

from scripts.kernel_lift import Graph, scratch_edges

from scripts.research.frame_provenance import N, Word, bundle_effect, commit, constant


def footprints(tape, graph, base):
    index = base + 2047
    value = index + 256
    header = [16, 2047, 256, 10, base, index, value]
    if base == 8:
        header.append(value + 256)
    memory = [constant(x) for x in header] + [
        constant(0) if index <= a < value else Word(origin=a) for a in range(base, value + 256)
    ]
    scratch = [constant(0)] * N
    by_tick = defaultdict(list)
    for op in graph.ops:
        by_tick[op.cycle].append(op)
    result = {}
    for tick, bundle in enumerate(tape):
        for op in by_tick[tick]:
            if op.engine == "store" or (op.engine == "load" and op.slot[0] != "const"):
                event = bundle_effect({op.engine: [op.slot]}, scratch, memory, tick=tick)
                result[op.index] = (event.reads, event.stores)
        event = bundle_effect(bundle, scratch, memory, tick=tick)
        commit(event, scratch, memory)
    return result


def memory_edges(ops, traces, *, stable_store_slots=False, frontier=False):
    """With stable STORE slot order, a later store may issue with its predecessor."""

    if frontier:
        from store_frontier import frontier_edges

        if not stable_store_slots:
            raise ValueError("the compact frontier requires stable STORE slot order")
        return frontier_edges(ops, traces)
    memory = {}
    for trace in traces:
        by_word = defaultdict(list)
        for idx, (reads, stores) in sorted(trace.items()):
            for word in reads | stores:
                by_word[word].append((idx, word in stores))
        for accesses in by_word.values():
            for at, (a, write_a) in enumerate(accesses):
                for b, write_b in accesses[at + 1 :]:
                    if not (write_a or write_b):
                        continue
                    ca, cb = ops[a].cycle, ops[b].cycle
                    if ca > cb:
                        raise ValueError("memory accesses are not in source order")
                    if stable_store_slots and write_a and write_b:
                        # emit appends STORE slots in source order, including vector stores.
                        memory[a, b] = 0
                    elif ca == cb and write_a and write_b:
                        memory[a, b] = memory[b, a] = 0
                    elif ca == cb:
                        reader, writer = (b, a) if write_a else (a, b)
                        memory[reader, writer] = max(memory.get((reader, writer), 0), 0)
                    else:
                        memory[a, b] = max(memory.get((a, b), 0), int(write_a))
    return memory


def make_graph(tape, *, stable_store_slots=False, frontier=False):
    from retiming_control import conservative_graph

    original, _ = conservative_graph(tape)
    traces = [footprints(tape, original, base) for base in (7, 8)]
    edges, raw = scratch_edges(original.ops)
    memory = memory_edges(original.ops, traces, stable_store_slots=stable_store_slots, frontier=frontier)
    for pair, lag in memory.items():
        edges[pair] = max(edges.get(pair, 0), lag)
    return Graph(original.ops, edges, len(memory), raw, memory), traces


def audit_graph(graph, traces, *, stable_store_slots=False, frontier=False):
    """Independent quadratic enumeration of every potentially conflicting pair."""
    if len(traces) != 2:
        raise ValueError("expected both ABI traces")
    expected = {op.index for op in graph.ops if op.engine == "store" or (op.engine == "load" and op.slot[0] != "const")}
    memory = graph.memory
    if frontier:
        from store_frontier import verify_frontier

        if not stable_store_slots:
            raise ValueError("the compact frontier requires stable STORE slot order")
        memory = memory_edges(graph.ops, traces, stable_store_slots=True)
        verify_frontier(graph.ops, graph.memory, memory)
        if any(graph.edges.get(pair, -1) < lag for pair, lag in graph.memory.items()):
            raise ValueError("compact edge missing from solver graph")
    counts = []
    for trace in traces:
        if set(trace) != expected:
            raise ValueError("incomplete or unexpected memory access inventory")
        items = sorted(trace.items())
        for idx, (reads, stores) in items:
            if graph.ops[idx].engine == "store":
                if not stores or reads:
                    raise ValueError("invalid store footprint")
            elif not reads or stores:
                raise ValueError("invalid load footprint")
        overlapping = 0
        same_tick = 0
        for pos, (a, (ra, wa)) in enumerate(items):
            for b, (rb, wb) in items[pos + 1 :]:
                if not (wa & (rb | wb) or wb & ra):
                    continue
                overlapping += 1
                ca, cb = graph.ops[a].cycle, graph.ops[b].cycle
                if ca == cb:
                    same_tick += 1
                    required = [(a, b, 0), (b, a, 0)] if wa and wb else ([(b, a, 0)] if wa else [(a, b, 0)])
                else:
                    required = [(a, b, int(bool(wa)))]
                if stable_store_slots and wa and wb:
                    required = [(a, b, 0)]
                for first, second, lag in required:
                    if memory.get((first, second), -1) < lag or (
                        not frontier and graph.edges.get((first, second), -1) < lag
                    ):
                        raise ValueError(
                            (
                                "missing conflicting memory precedence",
                                first,
                                second,
                                lag,
                            )
                        )
        counts.append({"overlap_pairs": overlapping, "same_tick_pairs": same_tick})
    return counts
