"""Check shared difference-path updates and unit-resource window envelopes."""

from itertools import product

from scripts.research.sparse_flow_service import Work, baseline, service, update


def test_unit_service_matches_exhaustive_thresholds():
    for windows in product(((2, 1), (1, 3), (2, 3), (0, 4)), repeat=4):
        expected = max(
            r + t + sum(head >= r and tail >= t for head, tail in windows) - 1
            for r, t in product({head for head, _ in windows}, {tail for _, tail in windows})
            if any(head >= r and tail >= t for head, tail in windows)
        )
        assert service(list(windows), Work(5000, {})) == expected


def test_sparse_release_and_tail_updates_match_complete_closure():
    edges = [(0, 1, 1), (0, 2, 1), (1, 3, -1), (2, 3, 2), (3, 4, 1), (1, 4, 1)]
    added = [(1, 2, 4), (2, 4, 5)]
    potential = [0, 1, 5, 7, 10]

    def graph(edges, sign):
        rows = [[] for _ in potential]
        for x, y, lag in edges:
            a, b = (x, y) if sign == 1 else (y, x)
            rows[a].append((b, lag))
        return rows

    for origin, sign in [(0, 1), (4, -1)]:
        work = Work(5000, {})
        common = graph(edges, sign)
        before = baseline(common, origin, potential, sign, work)
        delta = [((a, b, lag) if sign == 1 else (b, a, lag)) for a, b, lag in added]
        sparse = before | update(common, before, delta, work)
        expected = baseline(graph([*edges, *added], sign), origin, potential, sign, work)
        assert sparse == expected
