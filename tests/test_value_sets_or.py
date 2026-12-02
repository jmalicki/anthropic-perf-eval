"""ValueSets (verification/memory_alias.py): `x | c` with an unknown x and constant c takes
only the values c | m, m a submask of ~c (R31: `lazy | !1` is -2 or -1). Needed so the
dataflow replay bounds the bilinear record address FMA(select(b, s1, s0), lazy | !1, p)."""

from verification.memory_alias import AliasTerms, ValueSets


def test_or_with_constant_is_bounded():
    terms = AliasTerms()
    lazy = terms.mem(terms.const(5000))  # an input word: unbounded
    signed = terms.binop("|", lazy, terms.const(0xFFFFFFFE))
    assert ValueSets(terms).get(signed) == {0xFFFFFFFE, 0xFFFFFFFF}


def test_or_with_few_set_bits_stays_unbounded():
    terms = AliasTerms()
    lazy = terms.mem(terms.const(5000))
    assert ValueSets(terms).get(terms.binop("|", lazy, terms.const(1))) is None
