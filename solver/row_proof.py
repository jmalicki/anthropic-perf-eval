"""Verify exact integer row combinations over authoritative inequalities.

Every supplied row has the form sum(coeff[v] * v) <= rhs. The checker
accepts a nonnegative linear combination, optionally divided by a positive
integer. The resulting left side must equal the caller's target exactly.
The left side is integral, so the right side can be rounded down.
"""

from collections import Counter


SCHEMA = "integer-row-combination/1"


def verify(rows, integer_variables, proof, expected_lhs):
    """Return the verified upper bound on an integer linear expression.

    The caller supplies authoritative rows for the query and independently
    describes the target expression. Proofs supply only row IDs and weights.
    """
    if not isinstance(proof, dict) or set(proof) != {"schema", "terms", "divisor"} or proof["schema"] != SCHEMA:
        raise ValueError("invalid integer row proof schema")
    divisor = proof["divisor"]
    if type(divisor) is not int or divisor < 1:
        raise ValueError("divisor must be a positive integer")
    terms = proof["terms"]
    if not isinstance(terms, list) or not terms:
        raise ValueError("row proof requires a nonempty list of terms")
    total, rhs = Counter(), 0
    for term in terms:
        if not isinstance(term, (tuple, list)) or len(term) != 2:
            raise ValueError("expected row ID and weight")
        row, weight = term
        if not isinstance(row, str) or row not in rows:
            raise ValueError("unknown source row")
        if type(weight) is not int or weight < 1:
            raise ValueError("row weight must be a positive integer")
        coeff, bound = rows[row]
        if type(bound) is not int or any(type(c) is not int for c in coeff.values()):
            raise ValueError("source row must have integer coefficients and bound")
        for v, c in coeff.items():
            total[v] += weight * c
        rhs += weight * bound
    if any(v not in integer_variables or type(c) is not int or c == 0 for v, c in expected_lhs.items()):
        raise ValueError("target must be a normalized integer expression")
    if {v: c for v, c in total.items() if c} != {v: divisor * c for v, c in expected_lhs.items()}:
        raise ValueError("row combination does not derive the expected projection")
    return rhs // divisor
