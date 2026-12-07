from verification.memory_alias import (
    AliasTerms,
    MemLayout,
    ValueSets,
    Z3Encoder,
    overlap_rule,
    VALUE_BOUND,
    MASK,
)


def test_translation_cache_retains_predicate_offsets_and_variable_identity():
    terms = AliasTerms()
    e = Z3Encoder(terms, ValueSets(terms), MemLayout())
    x = terms.mem(terms.const(7))  # constrained to [0, VALUE_BOUND)
    y = terms.mem(terms.const(8))

    def add(t, c):
        return terms.binop("+", t, terms.const(c))

    def query(a, b, wa=1, wb=1):
        ea, eb = e.encode(a), e.encode(b)
        f = overlap_rule(ea, wa, eb, wb, e.ctx)
        result = e._solve(f, a, b, predicate=("overlap", wa, wb))
        assert result == e._solve_z3(f, a, b)
        return result

    assert query(x, terms.const(VALUE_BOUND)) == "unsat"
    assert query(add(x, 5), terms.const(VALUE_BOUND + 5)) == "unsat"
    assert e.translated_hits == 1
    assert query(add(x, MASK - 1), terms.const(VALUE_BOUND - 1)) == "unsat"
    assert e.translated_hits == 2
    assert query(x, terms.const(VALUE_BOUND - 1)) == "sat"
    assert query(x, terms.const(VALUE_BOUND), 2, 1) == "sat"
    assert query(y, terms.const(VALUE_BOUND)) == "unsat"
    assert e.translated_hits == 2
    a, b = add(x, 5), terms.const(VALUE_BOUND + 5)
    ea, eb = e.encode(a), e.encode(b)
    assert e._solve(ea != eb, a, b, predicate=("unequal",)) == "sat"
    assert e.translated_hits == 2


def test_translation_cache_keeps_repeated_variable_correlations():
    terms = AliasTerms()
    e = Z3Encoder(terms, ValueSets(terms), MemLayout())
    x, y = (terms.mem(terms.const(a)) for a in (7, 8))
    one = terms.const(1)
    a, b = terms.binop("+", x, one), terms.binop("+", y, one)
    ex, ey, ea, eb = (e.encode(t) for t in (x, y, a, b))
    assert e._solve(ex != ex, x, x, predicate=("unequal",)) == "unsat"
    assert e._solve(ea != ea, a, a, predicate=("unequal",)) == "unsat"
    assert e.translated_hits == 1
    assert e._solve(ea != eb, a, b, predicate=("unequal",)) == "sat"
    assert e.translated_hits == 1
