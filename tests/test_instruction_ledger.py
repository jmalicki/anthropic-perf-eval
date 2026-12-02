from dataclasses import replace

import z3

from scripts.instruction_ledger_examples import OPERATIONS, element_address, hash_fanout
from verification.instruction_ledger import Ledger, Program


def affine_task(samples=((0,), (1,), (2,), (8,))):
    return Ledger("array offset", 32, ("i",), "4*i + 12", "byte address", lambda i: 4 * i + 12, OPERATIONS, samples)


def test_address_minimum_and_unsat_evidence():
    report = element_address().report()
    assert report["verified_upper"] == report["certified_minimum"] == 2
    assert all(row["sample_core"] for row in report["rows"] if row["status"] == "UNSAT")


def test_omitted_two_constant_fma_cannot_certify_two():
    ledger = affine_task()
    for p in ledger.cheap_programs(2):
        if p.steps and p.steps[0][0] == "multiply_add":
            if sum(arg.startswith("$") for arg in p.steps[0][1:]) > 1:
                continue
        ledger.check(p)
    ledger.check(Program((("+", "i", "i"), ("multiply_add", "@0", 2, 12)), "@1"))
    report = ledger.report()
    assert report["verified_upper"] == 2
    assert report["certified_minimum"] is None
    assert any(row["status"] == "UNVISITED" for row in report["rows"])
    actual = ledger.check(Program((("multiply_add", "i", "$1", "$2"),), "@0"))
    assert actual.status == "SAT"
    assert actual.constants == {"$1": 4, "$2": 12}
    assert ledger.report()["certified_minimum"] == 1


def test_solver_budget_and_false_sample_fit_cannot_certify():
    complete = element_address()
    ledger = replace(complete)
    p = Program((("multiply_add", "i", "$1", "$2"),), "@0")
    for shape in complete.results:
        if shape != p:
            ledger.check(shape)
    assert complete.check(p, resource_limit=1).status == "UNSAT"
    aborted = ledger.check(p, resource_limit=1)
    assert aborted.status == "UNKNOWN"
    assert aborted.explanation.startswith("sample query:")
    assert ledger.report()["certified_minimum"] is None

    other = Ledger(
        "gray encoding",
        32,
        ("x",),
        "x XOR (x >> 1)",
        "exact word",
        lambda x: x ^ z3.LShR(x, 1),
        OPERATIONS,
        ((0,), (1,)),
    )
    false_fit = other.check(Program((("multiply_add", "x", "$m", "$b"),), "@0"))
    assert false_fit.status == "UNKNOWN"
    cex = false_fit.counterexample["x"]
    candidate = (false_fit.constants["$m"] * cex + false_fit.constants["$b"]) % 2**32
    assert candidate != cex ^ (cex >> 1)
    assert other.report()["verified_upper"] is None
    fixed = other.check(Program((), "x"))
    assert fixed.status == "UNSAT" and fixed.counterexample["x"] >= 2


def test_hash_exclusions_keep_uncovered_costs_open():
    ledger = hash_fanout()
    assert sum(r.status == "UNSAT" for r in ledger.results.values()) == 2
    # Even checking every zero- and one-slot program cannot cover the cheaper two-
    # and three-slot DAGs under the demonstrated four-slot implementation.
    for p in ledger.cheap_programs(4):
        ledger.check(p)
    report = ledger.report()
    assert report["verified_upper"] == 4
    assert report["certified_minimum"] is None
