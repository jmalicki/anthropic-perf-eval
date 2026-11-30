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
    alts = const_forms.vector_alternatives(site, {"b1": 1, "b2": 2}, 3, shiftable=True)
    assert {"vbroadcast", "valu_derive:add:b1:b2"} <= set(alts) and "mem_built" not in alts
    assert alts["valu_derive:add:b1:b2"]["ops"][0]["shiftable"] and not alts["vbroadcast"]["ops"][0].get("shiftable")
    inst = {"resources": {"alu": 12, "valu": 6, "load": 2, "store": 2, "flow": 1}, "horizon": 12,
            "sites": [{"id": "b3", "cohort_key": "vector_const", "alts": alts, "readers": []}]}
    check_format(inst)


def test_mem_built_is_refused_not_undercharged():
    with pytest.raises(const_forms.NotModelled, match="lease"):
        const_forms.vector_alternatives({"scalar": "s7"}, {"b1": 1}, 3, forms=("valu_derive", "mem_built"))


def tiny_chain_instance(scratch):
    """A = const 1 (load), B = A + A (alu reads A). A one-word value read by B must stay live to B's
    issue: with a second one-word value C forced into the same word before B issues, no address
    assignment exists. Returns (instance, schedule) with B late."""
    ops = lambda eng, preds: {"ops": [{"id": "op", "engine": eng, "preds": preds, "words": 1}], "out": "op"}
    inst = {"name": "tiny_chain", "resources": {"alu": 12, "valu": 6, "load": 2, "store": 2, "flow": 1},
            "scratch_words": scratch, "horizon": 6, "inputs": {}, "setup": {},
            "sites": [{"id": "A", "cohort_key": "c", "alts": {"load": ops("load", [])}, "readers": []},
                      {"id": "B", "cohort_key": "c", "alts": {"alu:add:1:1": ops("alu", ["site:A"])}, "readers": []},
                      {"id": "C", "cohort_key": "c", "alts": {"load": ops("load", [])}, "readers": []},
                      {"id": "D", "cohort_key": "c", "alts": {"alu": ops("alu", ["site:C"])}, "readers": []}]}
    sched = {"encoding": {"A": "load", "B": "alu:add:1:1", "C": "load", "D": "alu"},
             "ops": {"A.load.op": {"cycle": 0}, "C.load.op": {"cycle": 3}, "D.alu.op": {"cycle": 4},
                     "B.alu:add:1:1.op": {"cycle": 5}}}
    return inst, sched


def test_alu_derivation_extends_the_operand_lifetime_in_the_validator():
    inst, sched = tiny_chain_instance(scratch=4)
    sched["addrs"] = {"A.load.op": 0, "C.load.op": 1, "D.alu.op": 2, "B.alu:add:1:1.op": 3}
    assert validate(inst, sched)["ok"], validate(inst, sched)
    # A is read by B at cycle 5, so its word is busy until then: reusing it for C (written at 3) overlaps
    sched["addrs"]["C.load.op"] = 0
    bad = validate(inst, sched)
    assert not bad["ok"] and any("overlap" in e for e in bad["errors"]), bad
    # without the read (B reads nothing) the same placement is legal: the extension is the pred's doing
    free, free_sched = tiny_chain_instance(scratch=4)
    free["sites"][1]["alts"]["alu:add:1:1"]["ops"][0]["preds"] = []
    free_sched["addrs"] = {"A.load.op": 0, "C.load.op": 0, "D.alu.op": 2, "B.alu:add:1:1.op": 3}
    assert validate(free, free_sched)["ok"]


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


def test_whole_program_free_const_choice_is_certified_only_with_alu_forms(kernel_2r16):
    from solver.count_bounds import pipeline
    with pytest.raises(from_ssa.CutRefused, match="ALU-derived"):
        pipeline.stage1(kernel_2r16)
    cert = pipeline.stage1(kernel_2r16, forms=("load", "add_imm", "alu"))
    assert cert["U"] is not None and "contradiction" not in cert


# ---------------------------------------------------------------------------------------------
# Windows whose source derived a constant on the ALU
# ---------------------------------------------------------------------------------------------
@pytest.fixture(scope="module")
def kernel_alu_first(tmp_path_factory):
    """A greedy 3-round, batch-16 build with --greedy-const-policy alu-first: its source placement
    derives some constants on the scalar ALU."""
    path = tmp_path_factory.mktemp("alu_first") / "sched.json"
    subprocess.run([sys.executable, str(ROOT / "generate_ssa_kernel.py"), "--rounds", "3", "--batch-size", "16",
                    "--use-greedy", "-q", "--greedy-const-policy", "alu-first", "--greedy-barriers", "none",
                    "--greedy-priority", "wavefront", "--const-choice", "optimize", "--output-json", str(path)],
                   cwd=ROOT, check=True, capture_output=True, timeout=300)
    return json.loads(path.read_text())


def alu_sources(d):
    """(const op, lowered ALU op, encoding name or None): the source's ALU-derived constants."""
    ssa = {o["id"]: o for o in d["ssa_ops"]}
    producer_of = const_forms.producers_by_value(d["ssa_ops"])
    out = []
    for lo in d["ops"]:
        if lo.get("from_const_choice") is not None and lo["engine"] == "alu":
            op = ssa[lo["from_const_choice"]]
            try:
                enc = const_forms.source_alu_encoding(op, lo, d, producer_of)
            except from_ssa.CutRefused:
                enc = None
            out.append((op, lo, enc))
    return out


def test_source_alu_derivations_are_mapped_or_refused(kernel_alu_first):
    found = alu_sources(kernel_alu_first)
    assert found
    mapped = [x for x in found if x[2]]
    assert mapped, "no derivation the emitter listed was used by the source"
    for op, lo, enc in mapped:
        kind, opcode, a, b = enc.split(":")
        assert kind == "alu" and const_forms.check_relation(opcode, int(a), int(b), const_forms.const_value(op))
        assert any(e["enc"] == "alu" and e["opcode"] == opcode and [const_forms.wrap(v) for v in e["reads"]] == [int(a), int(b)]
                   for e in op["const_encodings"])


def test_alu_sourced_window_is_cut_and_keeps_every_optimal_encoding(kernel_alu_first):
    d = kernel_alu_first
    found = alu_sources(d)
    # The greedy's own derivations of live constants are outside the model (next test). To exercise the
    # window machinery on all of this source's ALU constants, declare every `a + b` pair of produced
    # constants as listed for them (a synthetic edit of the list, not a kernel the pipeline built); the
    # mapper still has to pick the pair by the scratch words the lowered op reads.
    producer_of = const_forms.producers_by_value(d["ssa_ops"])
    for op_, lo_, enc_ in found:
        if enc_:
            continue
        target = const_forms.const_value(op_)
        for a_ in producer_of:
            for b_ in producer_of:
                if a_ <= b_ and const_forms.check_relation("add", a_, b_, target):
                    op_["const_encodings"].append({"enc": "alu", "opcode": "add", "reads": [a_, b_]})
    found = alu_sources(d)
    mapped = [x for x in found if x[2]]
    assert len(mapped) == len(found), [x[0]["id"] for x in found if not x[2]]
    op, lo, enc = mapped[0]
    t0, t1 = max(0, op["cycle"] - 1), op["cycle"] + 2
    with pytest.raises(from_ssa.CutRefused, match="offer --const-forms"):
        from_ssa.cut(d, t0, t1)  # default forms: the ALU source is not described
    inst, source, rep = from_ssa.cut(d, t0, t1, forms=("load", "add_imm", "alu"))
    assert source["encoding"][str(op["id"])] == enc
    assert validate(inst, source, source["makespan"])["ok"]
    # the operands stay live to the derivation: each producer's value is read by the ALU op
    alu_op = next(o for o in next(s for s in inst["sites"] if s["id"] == str(op["id"]))["alts"][enc]["ops"])
    assert alu_op["engine"] == "alu" and alu_op["preds"]
    cert = bounds.derive(inst, schedule=source, schedule_source="source window placement")
    bounds.check_contains(cert, source["encoding"])
    cmp = compare(inst, cert)
    assert cmp["optimum"][0] == cmp["optimum"][1] <= cert["U"] and cmp["same_set"]


def test_greedy_own_derivation_outside_the_models_alternatives_is_refused(kernel_alu_first):
    d = copy.deepcopy(kernel_alu_first)
    op, lo, enc = next(x for x in alu_sources(d) if x[2])
    ssa_op = next(o for o in d["ssa_ops"] if o["id"] == op["id"])
    ssa_op["const_encodings"] = [e for e in ssa_op["const_encodings"] if e["enc"] != "alu"]
    t0, t1 = max(0, op["cycle"] - 1), op["cycle"] + 2
    with pytest.raises(from_ssa.CutRefused, match="not one of the model's listed derivations"):
        from_ssa.cut(d, t0, t1, forms=("load", "add_imm", "alu"))


def test_derivation_lifetime_binds_in_stage2():
    """Scratch of one word. A is loaded at cycle 0 (its reader has deadline 1); B is an ALU op reading A,
    released at cycle 3; C is a load. When B reads A, A's word stays busy to cycle 3, so C and B cannot
    share a word at cycle 3 and the makespan is 6. When B reads nothing A frees its word at cycle 1:
    C goes to cycle 1, B to 3, makespan 5."""
    from solver.count_bounds import stage2
    one = lambda eng, preds, **kw: {"ops": [{"id": "op", "engine": eng, "preds": preds, "words": 1, **kw}], "out": "op"}
    reader = lambda **kw: [{"id": "r", "engine": "store", "words": 0, **kw}]

    def instance(b_reads_a):
        return {"name": "lifetime", "resources": {"alu": 12, "valu": 6, "load": 2, "store": 2, "flow": 1},
                "scratch_words": 1, "horizon": 12, "inputs": {}, "setup": {},
                "sites": [{"id": "A", "cohort_key": "c", "alts": {"load": one("load", [])}, "readers": reader(deadline=1)},
                          {"id": "B", "cohort_key": "c",
                           "alts": {"alu:add:1:1": one("alu", ["site:A"] if b_reads_a else [], release=3)},
                           "readers": reader()},
                          {"id": "C", "cohort_key": "c", "alts": {"load": one("load", [])}, "readers": reader()}]}

    tight = stage2.solve(instance(True))
    loose = stage2.solve(instance(False))
    assert tight["status"] == loose["status"] == "OPTIMAL"
    assert tight["validation"]["ok"] and loose["validation"]["ok"]
    assert (loose["value"], tight["value"]) == (5, 6)
