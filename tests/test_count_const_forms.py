"""Constant-form producer for count bounds (solver/count_bounds/const_forms.py)."""
import copy
import json
import random
import subprocess
import sys
from pathlib import Path

import pytest

from solver.count_bounds import bounds, const_forms, from_ssa
from solver.count_bounds.__main__ import compare
from solver.count_bounds.instance import check_format

from solver.count_bounds.validate import validate

ROOT = Path(__file__).resolve().parent.parent
M = 1 << 32


def simulator(op, a, b):
    """problem.py's scalar ALU on words in [0, 2**32) (the result is reduced mod 2**32)."""
    return {"add": a + b, "sub": a - b, "mul": a * b, "shl": a << b if b < 64 else 0,
            "xor": a ^ b, "or": a | b}[op] % M


def test_relations_agree_with_the_simulator_on_edge_and_random_words():
    rng = random.Random(7)
    words = [0, 1, 2, 31, 32, 33, 0x7FFFFFFF, 0x80000000, 0xFFFFFFFF] + [rng.randrange(M) for _ in range(200)]
    for table in (const_forms.ALU_OPS, const_forms.VALU_OPS):
        for name, fn in table.items():
            for a in words:
                for b in words[:60]:
                    assert fn(a, b) == simulator(name, a, b), (name, a, b)


def test_relation_check_rejects_a_wrong_derivation():
    assert const_forms.check_relation("add", 3, 4, 7)
    assert const_forms.check_relation("sub", 3, 4, -1)  # wraps to 2**32 - 1
    assert not const_forms.check_relation("add", 3, 4, 8)


def test_derivable_pairs_is_exhaustive_over_the_given_values():
    values = {"a": 1, "b": 2, "c": 3, "d": 4}
    found = const_forms.derivable_pairs(values, 3)
    assert ("add", "a", "b") in found and ("sub", "d", "a") in found and ("xor", "a", "b") in found
    assert ("or", "a", "b") in found
    # every reported pair is a real relation, and every real relation over distinct sites is reported
    for op, x, y in found:
        assert const_forms.VALU_OPS[op](values[x], values[y]) == 3
    brute = {(op, x, y) for op, f in const_forms.VALU_OPS.items() for x in values for y in values
             if x != y and f(values[x], values[y]) == 3 and not (op in ("add", "xor", "or") and x > y)}
    assert set(found) == brute


def test_vector_alternatives_are_valid_instance_alternatives():
    site = {"scalar": "s7"}
    alts = const_forms.vector_alternatives(site, {"b1": 1, "b2": 2}, 3)
    assert {"vbroadcast", "mem_built", "valu_derive:add:b1:b2"} <= set(alts)
    inst = {"resources": {"alu": 12, "valu": 6, "load": 2, "store": 2, "flow": 1}, "horizon": 12,
            "sites": [{"id": "b3", "cohort_key": "vector_const", "alts": alts, "readers": []}]}
    check_format(inst)
    assert len([o for o in alts["mem_built"]["ops"] if o["engine"] == "store"]) == 8


@pytest.fixture(scope="module")
def kernel_2r16(tmp_path_factory):
    path = tmp_path_factory.mktemp("const_forms") / "sched.json"
    subprocess.run([sys.executable, str(ROOT / "generate_ssa_kernel.py"), "--rounds", "2", "--batch-size", "16",
                    "--use-greedy", "-q", "--output-json", str(path), "--save-kernel", str(path.with_name("k.json"))],
                   cwd=ROOT, check=True, capture_output=True, timeout=300)
    return json.loads(path.read_text())


def test_json_lists_the_emitters_const_encodings(kernel_2r16):
    consts = [o for o in kernel_2r16["ssa_ops"] if o["opcode"] == "const_choice"]
    assert consts and all(o["const_encodings"][:2] == [{"enc": "load"}, {"enc": "add_imm"}] for o in consts)
    producer_of = const_forms.producers_by_value(kernel_2r16["ssa_ops"])
    derived = 0
    for o in consts:
        for e in o["const_encodings"][2:]:
            a, b = e["reads"]
            assert const_forms.check_relation(e["opcode"], a, b, const_forms.const_value(o))
            assert const_forms.wrap(a) in producer_of and const_forms.wrap(b) in producer_of
            # emitted earlier: the producers have smaller ids, so the reads form no cycle
            assert producer_of[const_forms.wrap(a)] < o["id"] and producer_of[const_forms.wrap(b)] < o["id"]
            derived += 1
    assert derived


def const_window(d):
    c = min(o["cycle"] for o in d["ssa_ops"] if o["opcode"] == "const_choice")
    return c, c + 3


def test_alu_forms_are_offered_and_the_source_still_validates(kernel_2r16):
    t0, t1 = const_window(kernel_2r16)
    base, _, _ = from_ssa.cut(kernel_2r16, t0, t1)
    inst, source, rep = from_ssa.cut(kernel_2r16, t0, t1, forms=("load", "add_imm", "alu"))
    assert validate(inst, source, source["makespan"])["ok"]
    sites = {s["id"]: s for s in inst["sites"]}
    base_sites = {s["id"]: s for s in base["sites"]}
    extra = {sid: set(s["alts"]) - set(base_sites[sid]["alts"]) for sid, s in sites.items()
             if s["cohort_key"] == "const_choice"}
    assert any(extra.values())
    for sid, enc in ((sid, e) for sid, es in extra.items() for e in es):
        assert enc.startswith("alu:")
        (alu,) = sites[sid]["alts"][enc]["ops"]
        assert alu["engine"] == "alu" and alu["preds"]
    # baseline named and untouched
    assert all("load" in s["alts"] and "add_imm" in s["alts"] for s in sites.values() if s["cohort_key"] == "const_choice")
    assert [s["id"] for s in inst["sites"]] == [s["id"] for s in base["sites"]]


def test_reduced_stage2_keeps_every_optimal_encoding_with_alu_forms(kernel_2r16):
    t0, t1 = const_window(kernel_2r16)
    inst, source, _ = from_ssa.cut(kernel_2r16, t0, t1, forms=("load", "add_imm", "alu"))
    cert = bounds.derive(inst, schedule=source, schedule_source="source window placement")
    if source["makespan"] <= cert["U"]:
        bounds.check_contains(cert, source["encoding"])
    cmp = compare(inst, cert)
    assert cmp["optimum"][0] == cmp["optimum"][1] <= cert["U"]
    assert cmp["same_set"]
