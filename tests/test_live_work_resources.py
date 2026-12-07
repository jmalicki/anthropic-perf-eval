"""Check multi-arm reachability and jointly priced work against enumeration."""

from collections import Counter
from itertools import product
import os
from pathlib import Path
import subprocess
import sys


def exercise():
    from solver.live_work import WorkChoice, minimum_resource_choices

    parents = {
        "common": (),
        "payload": ("common",),
        "carrier": ("common",),
        "left": ("payload",),
        "right": ("payload",),
        "publish": ("left",),
        "side": ("right",),
    }
    roots = {"publish", "side"}
    weights = {
        "common": {"LOAD": 5},
        "payload": {"ALU": 5, "LOAD": 1},
        "carrier": {"ALU": 1, "LOAD": 2},
        "left": {},
        "right": {},
        "publish": {"ALU": 1},
        "side": {},
    }
    groups = {
        "consumer": {
            "source": WorkChoice({"left": ("payload",)}, {}),
            "new nexus": WorkChoice({"left": ("right", "carrier")}, {"FLOW": 1}),
            "new carrier": WorkChoice({"left": ("carrier",)}, {"FLOW": 2}),
        },
        "producer": {
            "source": WorkChoice({"right": ("payload",), "side": ("right",)}, {"FLOW": 1}),
            "reuse": WorkChoice({"right": ("carrier",), "side": ("right",)}, {"FLOW": 2}),
            "independent": WorkChoice({"right": (), "side": ("carrier",)}, {"FLOW": 3}),
        },
    }

    def observe(selection):
        graph = dict(parents)
        extra = Counter()
        for group, arm in zip(groups, selection, strict=True):
            graph.update(groups[group][arm].dependencies)
            extra.update(groups[group][arm].work)

        def ancestry(node):
            return {node}.union(*(ancestry(parent) for parent in graph[node]))

        live = set().union(*(ancestry(root) for root in roots))
        work = {r: sum(weights[n].get(r, 0) for n in live) for r in ("ALU", "LOAD", "FLOW")}
        return work, {r: extra[r] for r in work}, len(live)

    choices = list(product(*groups.values()))
    oracle = {arms: observe(arms) for arms in choices}
    for alu, load, flow in product((0, 2, 6, 7), (5, 6, 7, 8), (1, 3, 5, 6)):
        caps = dict(ALU=alu, LOAD=load, FLOW=flow)
        feasible = {
            k: (issued, replacement, live)
            for k, (issued, replacement, live) in oracle.items()
            if all(issued[r] + replacement[r] <= n for r, n in caps.items())
        }
        got = minimum_resource_choices(parents, roots, weights, groups, caps, 1)
        if not feasible:
            assert got["status"] == "INFEASIBLE" and got["witness"] is None
            continue
        assert got["status"] == "OPTIMAL"
        best = min(sum(a != "source" for a in arms) for arms in feasible)
        assert got["minimum_changes"] == got["change_bound"] == best
        witness = got["witness"]
        selected = tuple(witness["changes"].get(g, "source") for g in groups)
        issued, replacement, live = feasible[selected]
        assert witness["issued"] == issued and witness["replacement"] == replacement
        assert witness["live_issues"] == live
        assert witness["total"] == {r: issued[r] + replacement[r] for r in caps}

    caps = dict.fromkeys(("ALU", "LOAD", "FLOW"), 100)
    for arms in choices:
        fixed = dict(zip(groups, arms, strict=True))
        got = minimum_resource_choices(parents, roots, weights, groups, caps, 1, fixed_choices=fixed)
        assert got["witness"]["issued"] == oracle[arms][0]
        assert got["witness"]["replacement"] == oracle[arms][1]
    bad = {"loop": {"source": WorkChoice({"carrier": ("common",)}, {}), "loop": WorkChoice({"carrier": ("left",)}, {})}}
    try:
        minimum_resource_choices(parents, roots, weights, {**groups, **bad}, caps, 1)
    except ValueError as exc:
        assert "DAG" in str(exc)
    else:
        raise AssertionError("accepted a cycle in the union of source and alternative edges")


def test_live_work_resources():
    root = str(Path(__file__).resolve().parents[1])
    subprocess.run([sys.executable, __file__], check=True, env={**os.environ, "PYTHONPATH": root})


if __name__ == "__main__":
    exercise()
