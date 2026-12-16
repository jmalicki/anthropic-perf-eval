"""Derive cross-resource budgets from proved upper bounds on Boolean choices.

A receipt refers to two input rows and two positive multipliers. Replay
requires only the original window proofs and combine(), regardless of the
window endpoints or the policy that selected a receipt.
"""

from collections import Counter
from fractions import Fraction
from itertools import combinations
from math import gcd

Row = tuple[dict[int, int], int]
Receipt = tuple[int, int, int, int]


def _primitive(terms, upper):
    divisor = gcd(*terms.values()) or 1
    return {v: c // divisor for v, c in sorted(terms.items()) if c}, upper // divisor


def combine(row_i: Row, weight_i: int, row_j: Row, weight_j: int) -> Row:
    """Add the weighted inequalities, then round the integer upper bound down.

    The result's left side before division is a multiple of the coefficient
    gcd for every integer assignment. A bound below the Boolean minimum
    implies a contradiction, represented by 0 <= -1.
    """
    if any(type(w) is not int or w <= 0 for w in (weight_i, weight_j)):
        raise ValueError("expected positive integer weights")
    a, b = row_i
    c, d = row_j
    terms = {v: weight_i * k for v, k in a.items()}
    for v, k in c.items():
        terms[v] = terms.get(v, 0) + weight_j * k
    upper = weight_i * b + weight_j * d
    if upper < sum(k for k in terms.values() if k < 0):
        return {}, -1
    return _primitive(terms, upper)


def _budget(row):
    terms, upper = row
    # Fraction of the optional work that still fits after complementing
    # negative terms. A smaller fraction is a tighter budget.
    return Fraction(upper - sum(c for c in terms.values() if c < 0), sum(map(abs, terms.values())) or 1)


def _weights(a, b):
    ratios = Counter()
    for v, x in a.items():
        y = b.get(v, 0)
        if x * y < 0:
            divisor = gcd(x, y)
            ratios[abs(y) // divisor, abs(x) // divisor] += 1
    if ratios:
        p, q = min(ratios, key=lambda pair: (-ratios[pair], sum(pair), pair))
        return p, q, ratios[p, q]
    return None


def joint(rows: list[Row], resources: list[int]) -> list[Receipt]:
    """Select at most eight distinct nontrivial consequences of window pairs.

    Try up to four tight budgets per resource and 24 total. For each pair,
    choose the primitive ratio cancelling the most common opposite terms.
    Rank by residual budget, then cancellation count. Discovery is incomplete.
    """
    if len(rows) != len(resources):
        raise ValueError("each row needs its source cumulative")
    known = {}
    for row in rows:
        terms, upper = _primitive(*row)
        key = tuple(terms.items())
        known[key] = min(upper, known.get(key, upper))

    selected = []
    counts = Counter()
    for i in sorted(range(len(rows)), key=lambda i: _budget(rows[i])):
        resource = resources[i]
        if counts[resource] < 4 and rows[i][0]:
            selected.append(i)
            counts[resource] += 1
            if len(selected) == 24:
                break

    best = {}
    for i, j in combinations(sorted(selected), 2):
        if resources[i] == resources[j]:
            continue
        ratio = _weights(rows[i][0], rows[j][0])
        if not ratio:
            continue
        p, q, cancelled = ratio
        terms, upper = combine(rows[i], p, rows[j], q)
        if upper >= sum(c for c in terms.values() if c > 0) or sum(map(abs, terms.values())) >= 1 << 62:
            continue
        key = tuple(terms.items())
        if known.get(key, upper + 1) <= upper:
            continue
        receipt = (i, p, j, q)
        if not terms:
            return [receipt]
        score = (_budget((terms, upper)), -cancelled, receipt)
        if key not in best or score < best[key]:
            best[key] = score
            if len(best) > 8:
                del best[max(best, key=best.get)]
    return [receipt for _, _, receipt in sorted(best.values())]
