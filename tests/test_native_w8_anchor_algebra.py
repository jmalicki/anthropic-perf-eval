"""Check the integer service consequences independently of the native row emitter."""

import z3


def test_weighted_and_vector_anchor_consequences():
    m, s, k, j, e = z3.Ints("m s k j e")
    scalar_advanced, vector_advanced, horizon_advanced = z3.Ints("scalar_advanced vector_advanced horizon_advanced")
    vp, ap, vd, ad, compulsory_prefix = z3.Ints("vp ap vd ad compulsory_prefix")
    proof = z3.Solver()
    proof.add(m >= 11, k >= 0, j >= 0, e >= 0, e <= k)
    proof.add(scalar_advanced >= 0, vector_advanced >= 0, horizon_advanced >= 0)
    proof.add(vd >= 0, ad >= 0, ad + 8 * vd <= 64)
    proof.add(vp <= 38, 6177 - s + k <= vp + 6 * (m - 11) + vd)
    proof.add(3239 + 8 * s <= ap + 12 * (m - 11) + ad, 60 * m - 8 * k >= 52877)
    proof.add(z3.Implies(scalar_advanced == 0, ap <= 25 + 8 * j))
    proof.add(z3.Implies(vector_advanced == 0, vp <= 37 + e))
    proof.add(z3.Implies(horizon_advanced == 0, compulsory_prefix <= 330))
    proof.add(52655 <= compulsory_prefix + 60 * (m - 11) + 64)
    for claim in (
        m + horizon_advanced >= 883,
        6 * m + s - k + e + vector_advanced >= 6198,
        60 * m + 8 * j - 8 * k + 44 * scalar_advanced >= 52924,
    ):
        proof.push()
        proof.add(z3.Not(claim))
        assert proof.check() == z3.unsat
        proof.pop()
