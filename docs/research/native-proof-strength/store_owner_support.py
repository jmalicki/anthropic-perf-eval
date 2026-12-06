"""Check whether exact native variable permutations can exchange drain STORE owners."""

import argparse
from collections import Counter
from hashlib import sha256
import json
from pathlib import Path

from ortools.sat import cp_model_pb2

from drain import drain_bound
from endpoint import objective_cap, read_model, require, tighten

SOURCE = "2ba06456f1b1cc7217983e36f183c998bd617aa3e7bc210967681ce3330603a7"


def drain_owners(raw):
    capped = cp_model_pb2.CpModelProto.FromString(raw)
    objective_cap(capped, 882)
    _, _, bounds, ordinary, guarded, conditional = tighten(capped)
    proof = drain_bound(capped, 882, bounds, ordinary, guarded, conditional, include_owner_credits=True)
    return sorted(
        {
            clock
            for row in proof["store_clock_limits"].values()
            for clock, credit in row["owner_credits"].items()
            if credit > 0
        }
    )


def support_graph(rows, n, *, reverse_ids=False):
    edges = [set() for _ in range(n)]
    count = 0
    for row in rows:
        if row.enforcement_literal or not row.HasField("linear"):
            continue
        terms = Counter()
        pairs = list(zip(row.linear.vars, row.linear.coeffs, strict=True))
        if reverse_ids:
            pairs.reverse()
        for i, k in pairs:
            require(0 <= i < n, "unsupported affine reference")
            terms[n - 1 - i if reverse_ids else i] += k
        support = [i for i, k in terms.items() if k]
        if len(support) == 2:
            a, b = support
            edges[a].add(b)
            edges[b].add(a)
            count += 1
    return edges, count


def refine(edges, colors):
    signatures = [
        (old, tuple(sorted(colors[j] for j in neighbors))) for old, neighbors in zip(colors, edges, strict=True)
    ]
    # Sorting the palette ensures even the numeric colors are invariant under relabeling.
    palette = {signature: i for i, signature in enumerate(sorted(set(signatures)))}
    return [palette[signature] for signature in signatures]


def analyze(raw):
    require(sha256(raw).hexdigest() == SOURCE, "unexpected native export")
    model = cp_model_pb2.CpModelProto.FromString(raw)
    owners = drain_owners(raw)
    require(len(owners) == 32, "unexpected number of positive-credit STORE owners")
    n = len(model.variables)
    edges, count = support_graph(model.constraints, n)
    reversed_edges, reverse_count = support_graph(reversed(model.constraints), n, reverse_ids=True)
    require(reverse_count == count, "relabeling changed the row count")
    require(
        all({n - 1 - j for j in edges[i]} == reversed_edges[n - 1 - i] for i in range(n)), "relabeling changed an edge"
    )
    colors = reverse_colors = [0] * n
    rounds = []
    while True:
        require(colors == reverse_colors[::-1], "relabeling changed a color")
        sizes = Counter(colors)
        owner_sizes = Counter(colors[i] for i in owners)
        fixed = sum(sizes[colors[i]] == 1 for i in owners)
        rounds.append(
            {
                "round": len(rounds),
                "color_classes": len(sizes),
                "globally_fixed_owners": fixed,
                "unseparated_owner_pairs": sum(k * (k - 1) // 2 for k in owner_sizes.values()),
            }
        )
        if fixed == len(owners):
            break
        following = refine(edges, colors)
        require(len(set(following)) > len(sizes), "stable partition leaves an owner unresolved")
        colors = following
        reverse_colors = refine(reversed_edges, reverse_colors)
    return {
        "source_sha256": SOURCE,
        "native_variables": n,
        "binary_linear_rows": count,
        "undirected_edges": sum(map(len, edges)) // 2,
        "positive_credit_owner_ids": owners,
        "rounds": rounds,
        "relabel_check": "Reversed variable IDs, row order and affine term order; identical colors at every round.",
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    args = parser.parse_args()
    print(json.dumps(analyze(read_model(args.source)), indent=2))
