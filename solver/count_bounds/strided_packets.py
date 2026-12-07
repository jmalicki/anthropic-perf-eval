"""Price native demanded-packet readouts without counting their common exterior twice."""

from collections import Counter, defaultdict

from .providers import Port, Problem, Provider, Work, validate_cover
from .record_layouts import ENGINES


def _partition(graph, child_round):
    groups = defaultdict(list)
    exterior = []
    for op in graph["ssa_ops"]:
        region = op.get("region") or {}
        group = region.get("group")
        round_num = region.get("round")
        kind = region.get("kind")
        if group is not None and (
            (round_num == child_round - 1 and kind == "tree_access:gather")
            or (round_num == child_round and kind in ("tree_access:gather", "node_xor"))
        ):
            groups[group].append(op)
        else:
            exterior.append(op)
    return groups, exterior


def _work(ops):
    counts = Counter(op["engine"] for op in ops)
    return Work(**{engine: counts[engine] for engine in ENGINES})


def project(keep_graph, strided_graph, *, child_round):
    """Project two compiler emissions of one shared, child-first record layout.

    The two ports are the same group's parent and child prehash vectors.
    Stage 1 counts the selected producer; the ordinary native compiler still
    has to schedule the memory and scratch contracts of the resulting graph.
    """
    keep, keep_exterior = _partition(keep_graph, child_round)
    offered, offer_exterior = _partition(strided_graph, child_round)
    if keep.keys() != offered.keys() or _work(keep_exterior) != _work(offer_exterior):
        raise ValueError("packet choices must share the same exterior issue counts")

    lease = Port(f"forward-records:{child_round - 1}", "child-first-eight-word-read-lease")
    inputs = {lease}
    demand, providers, baseline, recipes = [], [], [], {}
    for group in sorted(keep):
        original = keep[group]
        alternative = offered[group]
        keep_work, strided_work = _work(original), _work(alternative)
        variants = [op for op in alternative if op["opcode"] == "demanded_packet_select"]
        if any(op["opcode"] == "demanded_packet_select" for op in original):
            raise ValueError("incumbent already uses demanded packet selects")
        if variants and (
            sorted(op["srcs"][-1]["Imm"] for op in variants) not in ([0, 1], [2, 3])
            or keep_work.load != strided_work.load
            or keep_work.load != 8
            or keep_work.store != strided_work.store
            or keep_work.store != 0
        ):
            raise ValueError(f"unexpected two-parity packet footprint at group {group}")
        if not variants and keep_work != strided_work:
            raise ValueError(f"untouched group {group} changed issue counts")

        prefix = f"packet:{child_round}:{group}"
        ports = tuple(
            Port(f"prehash:{round_num}:{group}", "deferred-c5-u32-v8") for round_num in (child_round - 1, child_round)
        )
        demand.extend(ports)
        state = Port(f"packet-state:{child_round}:{group}", "incoming-state-and-child-predicate")
        inputs.add(state)
        incumbent = Provider(f"{prefix}:keep", (lease, state), ports, keep_work)
        providers.append(incumbent)
        baseline.append(incumbent.id)
        if variants:
            provider = Provider(f"{prefix}:strided", (lease, state), ports, strided_work)
            providers.append(provider)
            recipes[provider.id] = [child_round, group, 2]

    if not demand:
        raise ValueError("no native packet readout sites")
    problem = Problem(
        tuple(sorted(inputs)), tuple(demand), tuple(providers), tuple(baseline), background=_work(keep_exterior)
    )
    return problem, recipes


def materialize(problem, recipes, cover):
    """Keep unselected sites in their normal emitter path."""
    validate_cover(problem, cover)
    return {"packet_strided_selects": [recipes[name] for name in cover if name in recipes]}
