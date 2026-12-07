"""Tests for verification.ssa_equivalence (SSA program vs SSA program, for all valid inputs).

Positive: the default emission is proved equal to every single emission option and to
combinations. Soundness: one op of a program is mutated (wrong constant, swapped select arms,
off-by-one load address) consistently in its SSA program and its kernel (kernel_dataflow proves
the two still agree); the checker must reject the mutant with a counterexample input, and the
two kernels must really write different words on that input on problem.Machine.
"""

import copy
import json
import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

pytest.importorskip("z3")

import scheduler_rs  # noqa: E402
from kernel_build_args import EMISSION_DEFAULTS  # noqa: E402
from problem import N_CORES, DebugInfo, Machine  # noqa: E402
from verification import ssa_equivalence as se  # noqa: E402
from verification.kernel_dataflow import check as dataflow_check  # noqa: E402

ROUNDS, BATCH, HEIGHT = 16, 8, 10
SHAPE = (ROUNDS, BATCH, HEIGHT)
HASH_STAGE2_CONST = 0x165667B1


def _build(tmp_path_factory, name, rounds=ROUNDS, batch=BATCH, **emission):
    path = tmp_path_factory.mktemp(name) / "sched.json"
    kwargs = dict(
        forest_height=HEIGHT,
        n_nodes=2 ** (HEIGHT + 1) - 1,
        batch_size=batch,
        rounds=rounds,
        enable_valu_shift=True,
        verbose=False,
        use_cpsat=False,
        output_json=str(path),
        **EMISSION_DEFAULTS,
    )
    kwargs.update(values_only=False)
    kwargs.update(emission)
    instrs, _ = scheduler_rs.build_tick_tock_kernel_ssa(**kwargs)
    with open(path) as f:
        sched = json.load(f)
    return {"instrs": json.loads(json.dumps(list(instrs)))}, sched


@pytest.fixture(scope="module")
def default(tmp_path_factory):
    return _build(tmp_path_factory, "default")


@pytest.fixture(scope="module")
def bits(tmp_path_factory):
    return _build(tmp_path_factory, "bits", cached_select="bits")


VARIANTS = {
    "merge-hash": {"merge_hash_stages": True},
    "mirrored": {"index_form": "mirrored"},
    "prune-dead-index": {"prune_dead_index": True},
    "bits": {"cached_select": "bits"},
    "bits-flow": {"cached_select": "bits-flow"},
    "mobius": {"cached_select": "mobius"},
    "bits-path": {"cached_select": "bits", "select_bit_source": "path"},
    "values-only": {"values_only": True},
    "merge+mirrored+bits": {"merge_hash_stages": True, "index_form": "mirrored", "cached_select": "bits"},
    "merge+mirrored+bits+depth4": {
        "merge_hash_stages": True,
        "index_form": "mirrored",
        "cached_select": "bits",
        "tree_reduce_max_depth": 4,
    },
}


@pytest.mark.parametrize("name", list(VARIANTS))
def test_default_equals_each_emission_option(tmp_path_factory, default, name):
    options = VARIANTS[name]
    _, sched = _build(tmp_path_factory, name, **options)
    result = se.check_equivalence(default[1], sched, values_only=bool(options.get("values_only")), shape=SHAPE)
    assert result.verdict == "proved", se.format_result(result)
    assert result.proved_words == result.compared == (BATCH if options.get("values_only") else 2 * BATCH)


def test_two_round_combination_is_proved(tmp_path_factory):
    _, a = _build(tmp_path_factory, "r2a", rounds=2, batch=32)
    _, b = _build(
        tmp_path_factory, "r2b", rounds=2, batch=32, merge_hash_stages=True, index_form="mirrored", cached_select="bits"
    )
    result = se.check_equivalence(a, b, shape=(2, 32, HEIGHT))
    assert result.verdict == "proved", se.format_result(result)


# ======================================================================

# Mutations: the same change in the SSA program and in the kernel
# ======================================================================


def _run_machine(instrs, image):
    machine = Machine(list(image), list(instrs), DebugInfo(scratch_map={}), n_cores=N_CORES, trace=False)
    machine.enable_pause = False
    machine.enable_debug = False
    machine.prints = False
    machine.run()
    return machine.mem


def _mutate(built, pick, change):
    """Apply `change(ssa_op, kernel_slot)` to the first SSA op `pick` accepts (and its one
    lowered slot), and return the mutant (kernel, sched)."""
    kernel, sched = copy.deepcopy(built[0]), copy.deepcopy(built[1])
    lowered = {}
    for op in sched["ops"]:
        lowered.setdefault(op["id"], []).append(op)
    for op in sched["ssa_ops"]:
        lows = lowered.get(op["id"], [])
        if len(lows) == 1 and pick(op, lows[0]):
            low = lows[0]
            want = [str(v) for v in low["slot"]]
            # The kernel starts with a pause bundle, so schedule cycle c is bundle c + 1.
            bundle = kernel["instrs"][low["cycle"] + 1].get(low["engine"], [])
            slot = next(s for s in bundle if [str(v) for v in s] == want)
            change(op, slot)
            assert dataflow_check(kernel, sched).ok, "mutation is not the same in the SSA program and the kernel"
            return kernel, sched
    raise AssertionError("no op to mutate")


def _assert_rejected_on_machine(base, mutant, values_only=False):
    result = se.check_equivalence(base[1], mutant[1], values_only=values_only, shape=SHAPE)
    assert result.verdict == "counterexample", se.format_result(result)
    d = result.difference
    got_a = _run_machine(base[0]["instrs"], d.image)
    got_b = _run_machine(mutant[0]["instrs"], d.image)
    assert got_a[d.address] == d.value_a
    assert got_b[d.address] == d.value_b
    assert d.value_a != d.value_b
    return result


def _vreg_addr(sched, vid):
    for key, addr in sched["vreg_to_addr"].items():
        if key.startswith(f"VReg {{ id: {vid},"):
            return addr
    raise KeyError(vid)


def test_wrong_hash_constant_is_rejected(default):
    def change(op, slot):
        op["srcs"][0]["Imm"] += 1
        slot[-1] = int(slot[-1]) + 1

    mutant = _mutate(
        default, lambda op, low: op["opcode"] == "const_choice" and op["srcs"][0]["Imm"] == HASH_STAGE2_CONST, change
    )
    _assert_rejected_on_machine(default, mutant)


@pytest.mark.parametrize("which", ["default", "bits"])
def test_swapped_select_arms_are_rejected(default, bits, which):
    built = {"default": default, "bits": bits}[which]

    def change(op, slot):
        op["srcs"][1], op["srcs"][2] = op["srcs"][2], op["srcs"][1]
        slot[3], slot[4] = slot[4], slot[3]

    mutant = _mutate(built, lambda op, low: op["opcode"] == "select_choice" and low["slot"][0] == "vselect", change)
    _assert_rejected_on_machine(built, mutant)
    # A rewritten program against the mutant of another emission is rejected too.
    if which == "bits":
        _assert_rejected_on_machine(default, mutant)


def test_off_by_one_load_address_is_rejected(default):
    sched = default[1]
    one = next(op for op in sched["ssa_ops"] if op["opcode"] == "const_choice" and op["srcs"][0]["Imm"] == 1)
    one_vid = int(one["dest"][1:].split("_")[0])

    def change(op, slot):
        op["srcs"][1] = {"VReg": {"id": one_vid, "width": "scalar"}}
        slot[3] = _vreg_addr(sched, one_vid)

    # The address of the root node, forest_values_p + 0 (the zero VReg), becomes + 1.
    mutant = _mutate(
        default,
        lambda op, low: op["opcode"] == "+" and low["engine"] == "alu" and op["srcs"][1].get("VReg", {}).get("id") == 0,
        change,
    )
    _assert_rejected_on_machine(default, mutant)


def test_values_only_build_differs_in_indices_unless_declared(tmp_path_factory, default):
    vo = _build(tmp_path_factory, "vo", values_only=True)
    result = _assert_rejected_on_machine(default, vo)
    assert result.difference.region == "indices[0]"
    assert se.check_equivalence(default[1], vo[1], values_only=True, shape=SHAPE).verdict == "proved"


def test_z3_unknown_is_never_a_pass(monkeypatch, default, bits):
    monkeypatch.setattr(se.Sweeper, "_prove", lambda self, x, y, deep: "unknown")
    result = se.check_equivalence(default[1], bits[1], shape=SHAPE)
    assert result.verdict == "unproved"


# ======================================================================

# Normaliser and memory model
# ======================================================================


def _terms():
    layout = se.Layout.from_params(2, 8, 2)
    return se.NormTerms(layout, layout.sample_images(8, 0)), layout


def test_normal_forms_merge_rewritten_hash_stages():
    """R8 by normalisation alone: stage 3 of stage 2 equals the merged form."""
    from verification.rewrites import merged_stage_constants

    T, layout = _terms()
    a = T.mem(T.const(layout.values_p))
    x = T.fma(a, T.const(33), T.const(0x165667B1))
    stage3 = T.binop("^", T.binop("+", x, T.const(0xD3A2646C)), T.binop("<<", x, T.const(9)))
    m1, c1, m2, c2 = merged_stage_constants(2)
    merged = T.binop("^", T.fma(a, T.const(m1), T.const(c1)), T.fma(a, T.const(m2), T.const(c2)))
    assert stage3 == merged


def test_fma_with_non_boolean_factor_is_not_a_select():
    T, layout = _terms()
    a, b = T.mem(T.const(layout.values_p)), T.mem(T.const(layout.values_p + 1))
    assert T.defs[T.fma(a, b, T.const(0))][0] == "*"
    bit = T.binop("&", a, T.const(1))
    assert T.defs[T.fma(bit, b, a)][0] == "sel"


def test_signed_low_bit_exposes_the_bounded_address():
    terms, layout = _terms()
    value = terms.mem(terms.const(layout.values_p))
    bit = terms.binop("&", value, terms.const(1))
    mask = terms.const(0xFFFF_FFFE)
    for left, right in ((mask, value), (value, mask)):
        signed = terms.binop("|", left, right)
        address = terms.fma(signed, terms.const(-3), terms.const(10))
        assert address == terms.linear(16, [(bit, -3)])
        assert terms.iv[address] == (13, 16)


def test_constant_select_arms_require_a_bit_to_be_affine():
    T, layout = _terms()
    raw = T.mem(T.const(layout.values_p))
    bit = T.binop("&", raw, T.const(1))
    true, false = T.const(0xFFFF_FFFF), T.const(2)
    selected = T.select(bit, true, false)
    assert T.defs[selected][0] == "sel"  # A temporal store still sees the decision tree.
    assert T.linear(0, [(selected, 1)]) == T.linear(2, [(bit, -3)])
    unrestricted = T.select(raw, true, false)
    assert T.linear(0, [(unrestricted, 1)]) == unrestricted


def test_temporal_address_sets_keep_wrapped_offsets_and_cap_products():
    terms, layout = _terms()
    addresses = [*range(layout.forest_p, layout.forest_p + layout.n_nodes), *layout.value_words()]
    bits = [terms.binop("&", terms.mem(terms.const(address)), terms.const(1)) for address in addresses[:13]]
    possible = se._TemporalValueSets(terms)
    assert possible.get(terms.linear(1, [(bits[0], -3)])) == {1, 0xFFFF_FFFE}
    many = terms.linear(0, [(bit, 1 << i) for i, bit in enumerate(bits)])
    assert possible.get(many) is None


def test_affine_lut_requires_both_bits_and_equal_inner_differences():
    T, layout = _terms()
    a, b = T.mem(T.const(layout.values_p)), T.mem(T.const(layout.values_p + 1))
    first, second = (T.binop("&", term, T.const(1)) for term in (a, b))

    def lut(c, d, tt):
        return T.select(c, T.select(d, T.const(tt), T.const(4)), T.select(d, T.const(6), T.const(8)))

    good = lut(first, second, 2)
    assert T.defs[good][0] == "sel"
    assert T.linear(0, [(good, 1)]) == T.linear(8, [(first, -4), (second, -2)])
    for rejected in (lut(a, second, 2), lut(first, b, 2), lut(first, second, 3)):
        assert T.linear(0, [(rejected, 1)]) == rejected


def test_guarded_two_bit_path_select_normalizes_to_mirror_update():
    T, layout = _terms()
    a, b = T.mem(T.const(layout.values_p)), T.mem(T.const(layout.values_p + 1))
    one, two, three = (T.const(n) for n in (1, 2, 3))
    first, second = T.binop("&", a, one), T.binop("&", b, one)

    def path(c, f):
        return T.select(c, T.select(f, three, two), f)

    assert path(first, second) == T.fma(first, two, second)
    assert T.defs[path(a, second)][0] == "sel"
    assert T.defs[path(first, b)][0] == "sel"


def test_two_select_digit_with_dynamic_or_wrapping_weight():
    terms, layout = _terms()
    words = [terms.mem(terms.const(layout.values_p + i)) for i in range(3)]
    high, low = [terms.binop("&", value, terms.const(1)) for value in words[:2]]
    for delta in (words[2], terms.const(0xFFFF_FFFF)):
        upper = terms.binop("+", delta, terms.const(1))
        inner = terms.select(low, upper, delta)
        assert terms.select(high, inner, low) == terms.fma(high, delta, low)
        wrong = terms.select(low, terms.binop("+", delta, terms.const(2)), delta)
        assert terms.select(high, wrong, low) != terms.fma(high, delta, low)


def test_precondition_folding_matches_layout():
    T, layout = _terms()
    assert T.const_value(T.mem(T.const(4))) == layout.forest_p
    assert T.const_value(T.mem(T.const(layout.indices_p))) == 0
    assert T.const_value(T.mem(T.const(layout.values_p))) is None


def _op(i, opcode, dest, srcs):
    return {
        "id": i,
        "opcode": opcode,
        "dest": dest,
        "cycle": 0,
        "source_info": {},
        "srcs": [{"Imm": s} if isinstance(s, int) else {"VReg": {"id": s[0], "width": "scalar"}} for s in srcs],
    }


def _program(store_value_from_load: bool):
    """Store to values[0]; the program also loads values[0]. The load precedes the store only
    if the stored value depends on it."""
    layout = se.Layout.from_params(2, 8, 2)
    ops = [
        _op(0, "const_choice", "v1_s", [layout.values_p]),
        _op(1, "load", "v2_s", [(1,)]),
        _op(2, "const_choice", "v3_s", [7]),
        _op(3, "+", "v4_s", [(2,), (3,)]),
        _op(4, "store", None, [(1,), (4,) if store_value_from_load else (3,)]),
    ]
    return {"ssa_ops": ops, "vector_group_lanes": {}}


def test_memory_order_is_checked():
    ok = se.check_equivalence(_program(True), _program(True), shape=(2, 8, 2))
    assert ok.verdict == "proved", se.format_result(ok)
    bad = se.check_equivalence(_program(False), _program(False), shape=(2, 8, 2))
    assert bad.verdict == "unproved"
    assert any("not ordered before the store" in u for u in bad.unproved)


def _bank_program(
    *,
    transformed=False,
    restore=True,
    polarity=True,
    collide=False,
    frame_write=False,
    clobber=False,
    early_reload=False,
):
    ops = []

    def emit(opcode, *srcs, width="s"):
        vid = len(ops) + 1
        ops.append(_op(vid, opcode, f"v{vid}_{width}" if width else None, srcs))
        return (vid,)

    vp = emit("load", 6)
    ip = emit("load", 5)
    x = emit("load", vp)
    cond = emit("&", x, 1)
    false_vec = emit("vbroadcast", 7, width="v")
    if not transformed:
        chosen = emit("select", cond, 23, 7)
        result = emit("vbroadcast", chosen, width="v")
    else:
        emit("vstore", ip, false_vec, width=None)
        if early_reload:
            result = emit("vload", ip, width="v")
        for lane in range(8):
            bank = emit("+", ip, lane)
            sink = emit("+", ip, lane + 8)
            if collide and lane == 0:
                sink = emit("+", ip, 1)
            arms = (bank, sink) if polarity else (sink, bank)
            address = emit("select", cond, *arms)
            emit("store", address, 23, width=None)
        if clobber:
            emit("store", ip, 99, width=None)
        if not early_reload:
            result = emit("vload", ip, width="v")
        if restore:
            zero = emit("vbroadcast", 0, width="v")
            emit("vstore", ip, zero, width=None)
            sink_base = emit("+", ip, 8)
            emit("vstore", sink_base, zero, width=None)
    emit("vstore", vp, result, width=None)
    if frame_write:
        emit("store", 7, 99, width=None)
    return {"ssa_ops": ops, "vector_group_lanes": {}}


def _bank_check(**options):
    values_only = options.pop("values_only", False)
    return se.check_temporal_equivalence(
        _bank_program(), _bank_program(transformed=True, **options), values_only=values_only, shape=(2, 16, 2)
    )


def test_temporal_bank_select_proves_both_layouts():
    results = _bank_check()
    assert [result.layout.forest_p for result in results] == [7, 8]
    assert all(result.ok for result in results), [se.format_result(r) for r in results]


@pytest.mark.parametrize(
    "mutation",
    [
        {"polarity": False},
        {"collide": True},
        {"clobber": True},
        {"early_reload": True},
        {"restore": False},
        {"frame_write": True, "values_only": True},
    ],
)
def test_temporal_bank_mutations_are_counterexamples(mutation):
    results = _bank_check(**mutation)
    assert [result.verdict for result in results] == ["counterexample", "counterexample"]


def test_temporal_values_only_allows_index_clobber():
    results = _bank_check(restore=False, values_only=True)
    assert all(result.ok for result in results), [se.format_result(r) for r in results]


def test_temporal_dynamic_load_reads_the_selected_version():
    def program(transformed):
        ops = [
            _op(1, "load", "v1_s", [6]),
            _op(2, "load", "v2_s", [5]),
            _op(3, "load", "v3_s", [(1,)]),
            _op(4, "&", "v4_s", [(3,), 1]),
            _op(5, "+", "v5_s", [(2,), 1]),
        ]
        if transformed:
            ops += [
                _op(6, "store", None, [(2,), 23]),
                _op(7, "select", "v7_s", [(4,), (2,), (5,)]),
                _op(8, "load", "v8_s", [(7,)]),
                _op(9, "store", None, [(2,), 0]),
            ]
        else:
            ops.append(_op(8, "select", "v8_s", [(4,), 23, 0]))
        ops.append(_op(10, "store", None, [(1,), (8,)]))
        return {"ssa_ops": ops, "vector_group_lanes": {}}

    results = se.check_temporal_equivalence(program(False), program(True), shape=(2, 8, 2))
    assert all(result.ok for result in results), [se.format_result(r) for r in results]


def test_temporal_conditional_final_store_updates_one_word():
    ops = [
        _op(1, "load", "v1_s", [6]),
        _op(2, "load", "v2_s", [5]),
        _op(3, "load", "v3_s", [(1,)]),
        _op(4, "&", "v4_s", [(3,), 1]),
        _op(5, "+", "v5_s", [(2,), 1]),
    ]
    a = {
        "vector_group_lanes": {},
        "ssa_ops": ops
        + [
            _op(6, "select", "v6_s", [(4,), 23, 0]),
            _op(7, "select", "v7_s", [(4,), 0, 23]),
            _op(8, "store", None, [(2,), (6,)]),
            _op(9, "store", None, [(5,), (7,)]),
        ],
    }
    b = {
        "vector_group_lanes": {},
        "ssa_ops": ops
        + [
            _op(6, "select", "v6_s", [(4,), (2,), (5,)]),
            _op(7, "store", None, [(6,), 23]),
        ],
    }
    results = se.check_temporal_equivalence(a, b, shape=(2, 8, 2))
    assert all(result.ok for result in results), [se.format_result(r) for r in results]


def test_temporal_vector_load_checks_tail_in_each_layout():
    a = _bank_program()
    b = _bank_program()
    # Dead value, still live as an instruction. The load's high lane is the first word
    # after upstream memory and the first word of the local extra space.
    vid = len(b["ssa_ops"]) + 1
    b["ssa_ops"] += [
        _op(vid, "load", f"v{vid}_s", [6]),
        _op(vid + 1, "+", f"v{vid + 1}_s", [(vid,), 9]),
        _op(vid + 2, "vload", f"v{vid + 2}_v", [(vid + 1,)]),
    ]
    upstream, local = se.check_temporal_equivalence(a, b, shape=(2, 16, 2))
    assert upstream.verdict == "unproved"
    assert any("outside memory" in reason for reason in upstream.unproved)
    assert local.ok


def test_temporal_cli_requires_both_proofs(tmp_path):
    a = _bank_program()
    b = _bank_program(transformed=True, restore=False)
    assert _main(tmp_path, a, b, "--temporal-memory", "--shape", "2", "16", "2") == 1
    assert _main(tmp_path, a, b, "--temporal-memory", "--shape", "2", "16", "2", "--values-only") == 0


# ======================================================================

# Small synthetic programs: A computes values[0] + 7 and stores it to values[0]
# ======================================================================


TINY = (2, 8, 2)
TINY_LAYOUT = se.Layout.from_params(*TINY)


class _Prog:
    """Scalar SSA program builder: x = values[0]; ...; store(result)."""

    def __init__(self):
        self.ops = []
        self.vp = self.const(TINY_LAYOUT.values_p)
        self.x = self.op("load", self.vp)

    def _add(self, opcode, srcs, dest=True):
        vid = 100 + len(self.ops)
        self.ops.append(
            {
                "id": len(self.ops),
                "opcode": opcode,
                "dest": f"v{vid}_s" if dest else None,
                "cycle": 0,
                "source_info": {},
                "srcs": srcs,
            }
        )
        return vid

    def const(self, c):
        return self._add("const_choice", [{"Imm": c}])

    def op(self, opcode, *srcs):
        return self._add(opcode, [{"VReg": {"id": s, "width": "scalar"}} for s in srcs])

    def plus7(self):
        return self.op("+", self.x, self.const(7))

    def store(self, value, addr=None):
        self._add(
            "store",
            [
                {"VReg": {"id": self.vp if addr is None else addr, "width": "scalar"}},
                {"VReg": {"id": value, "width": "scalar"}},
            ],
            dest=False,
        )
        return {"ssa_ops": self.ops, "vector_group_lanes": {}}


def _a():
    p = _Prog()
    return p.store(p.plus7())


def _samples_agree(a, b):
    """The final memories agree on every sample input the checker uses, so a verdict on these
    programs comes from the prover, not from sampling."""
    for image in TINY_LAYOUT.sample_images(32, 0):
        image = [int(v) for v in image]
        if se.final_memory(a, image) != se.final_memory(b, image):
            return False
    return True


def _check(b):
    return se.check_equivalence(_a(), b, shape=TINY)


def test_z3_rejects_select_on_a_rare_value():
    p = _Prog()
    r = p.plus7()
    b = p.store(p.op("select", p.op("==", p.x, p.const(0x12345)), p.op("+", p.x, p.const(8)), r))
    assert _samples_agree(_a(), b)
    result = _check(b)
    assert result.verdict == "unproved" and result.stats.sat > 0


def test_z3_rejects_multiply_add_of_a_rare_comparison():
    p = _Prog()
    b = p.store(p.op("multiply_add", p.op("==", p.x, p.const(0x777)), p.const(1), p.plus7()))
    assert _samples_agree(_a(), b)
    assert _check(b).verdict == "unproved"


def test_z3_rejects_xor_of_a_rare_masked_comparison():
    p = _Prog()
    masked = p.op("&", p.x, p.const(0xFFFFF))
    b = p.store(p.op("^", p.plus7(), p.op("==", masked, p.const(0x1234))))
    assert _samples_agree(_a(), b)
    assert _check(b).verdict == "unproved"


def test_difference_only_outside_the_precondition_is_proved():
    """x == 2^30 is never true for inputs below 2^30: proved by the interval fact on the load."""
    p = _Prog()
    b = p.store(p.op("+", p.plus7(), p.op("==", p.x, p.const(1 << 30))))
    assert _samples_agree(_a(), b)
    result = _check(b)
    assert result.verdict == "proved", se.format_result(result)
    assert result.stats.queries > 0


def test_case_split_proves_a_select_identity():
    """sel(x & 1, x + 8, x + 7) == x + 7 + (x & 1): needs the split on the 0/1 condition."""
    p = _Prog()
    bit = p.op("&", p.x, p.const(1))
    b = p.store(p.op("select", bit, p.op("+", p.x, p.const(8)), p.plus7()))
    q = _Prog()
    bit_q = q.op("&", q.x, q.const(1))
    a = q.store(q.op("+", q.plus7(), bit_q))
    result = se.check_equivalence(a, b, shape=TINY)
    assert result.verdict == "proved", se.format_result(result)
    assert result.stats.split_cases > 0


def test_memo_does_not_share_answers_across_ranges():
    """(c & 1) == c holds for c in [0, 1] but not for c in [0, 3]: same structure, different
    cut-point ranges, so the two queries must not share a memo entry."""
    T = se.NormTerms(TINY_LAYOUT, TINY_LAYOUT.sample_images(4, 0))
    x = T.mem(T.const(TINY_LAYOUT.values_p))
    sweeper = se.Sweeper(T, 5000, 100)
    answers = []
    for mask in (1, 3):
        c = T.binop("&", x, T.const(mask))
        sweeper.mask[c] = se.BOTH  # shared by both programs: a cut point
        answers.append(sweeper._prove(T.binop("&", c, T.const(1)), c, False))
    assert answers == ["unsat", "sat"]
    assert len(sweeper.memo) == 2


def test_dangling_vreg_is_an_error():
    p = _Prog()
    b = p.store(p.op("+", p.plus7(), 999))
    with pytest.raises(se.EquivalenceError, match="undefined VReg"):
        _check(b)


def test_value_dead_division_that_may_trap_is_not_proved():
    p = _Prog()
    divisor = p.op("-", p.x, p.const(5))
    b = p.store(p.op("multiply_add", p.op("//", p.x, divisor), p.const(0), p.plus7()))
    result = _check(b)
    assert result.verdict == "unproved"
    assert any("may be 0" in u for u in result.unproved)


def test_value_dead_load_outside_memory_is_not_proved():
    p = _Prog()
    wild = p.op("load", p.op("+", p.vp, p.x))
    b = p.store(p.op("multiply_add", wild, p.const(0), p.plus7()))
    result = _check(b)
    assert result.verdict == "unproved"
    assert any("outside memory" in u for u in result.unproved)


def test_word_stored_twice_is_an_error():
    p = _Prog()
    r = p.plus7()
    p.store(r)
    b = p.store(r)
    with pytest.raises(se.EquivalenceError, match="more than once"):
        _check(b)


def test_non_constant_store_address_is_an_error():
    p = _Prog()
    b = p.store(p.plus7(), addr=p.op("+", p.vp, p.op("&", p.x, p.const(1))))
    with pytest.raises(se.EquivalenceError, match="non-constant address"):
        _check(b)


def test_shape_must_match_recorded_run_options():
    a = dict(_a(), run_options={"rounds": 2, "batch_size": 8, "forest_height": 2})
    with pytest.raises(se.EquivalenceError, match="disagree"):
        se.check_equivalence(a, _a(), shape=(2, 16, 2))
    b = dict(_a(), run_options={"rounds": 2, "batch_size": 16, "forest_height": 2})
    with pytest.raises(se.EquivalenceError, match="disagree"):
        se.check_equivalence(a, b)
    assert se.check_equivalence(a, _a()).verdict == "proved"


# ======================================================================

# Malformed programs are input errors or not proved, never PROVED (pre-merge review)
# ======================================================================


def _redefine(prog, vid, opcode, srcs, cycle=0):
    """Append an op that defines v`vid` again."""
    prog.ops.append(
        {
            "id": len(prog.ops),
            "opcode": opcode,
            "dest": f"v{vid}_s",
            "cycle": cycle,
            "source_info": {},
            "srcs": [{"VReg": {"id": s, "width": "scalar"}} for s in srcs],
        }
    )


def test_two_live_definitions_of_one_vreg_are_an_error():
    # B: r = x + 7, then a second live r = x + 8; the store reads r.
    p = _Prog()
    r = p.plus7()
    _redefine(p, r, "+", [p.x, p.const(8)])
    b = p.store(r)
    with pytest.raises(se.EquivalenceError, match="not single assignment"):
        _check(b)


def test_a_dead_definition_is_not_part_of_the_program():
    # B: a dead (cycle -1) r = x + 7, then the live r = x + 8: B stores x + 8, not A's x + 7.
    p = _Prog()
    c7, c8 = p.const(7), p.const(8)
    r = p.op("+", p.x, c7)
    p.ops[-1]["cycle"] = -1
    _redefine(p, r, "+", [p.x, c8])
    b = p.store(r)
    assert _check(b).verdict == "counterexample"


def test_a_read_of_a_dead_only_definition_is_an_error():
    # B's live op reads a constant whose only definition is dead.
    p = _Prog()
    c7 = p.const(7)
    p.ops[-1]["cycle"] = -1
    b = p.store(p.op("+", p.x, c7))
    with pytest.raises(se.EquivalenceError, match="undefined VReg"):
        _check(b)


def test_constant_alternatives_with_one_immediate_are_allowed():
    p = _Prog()
    c7 = p.const(7)
    p.ops.append(
        {"id": len(p.ops), "opcode": "const", "dest": f"v{c7}_s", "cycle": 0, "source_info": {}, "srcs": [{"Imm": 7}]}
    )
    b = p.store(p.op("+", p.x, c7))
    assert _check(b).verdict == "proved"


def _with_store_outside_memory(p):
    r = p.plus7()
    p.store(r)
    return p.store(r, addr=p.const(TINY_LAYOUT.mem_size + 5))


def test_a_store_outside_memory_is_a_trap():
    b = _with_store_outside_memory(_Prog())
    for result in (
        se.check_equivalence(_a(), b, values_only=True, shape=TINY),  # B only, values only
        se.check_equivalence(_a(), b, shape=TINY),  # B only, all words
        se.check_equivalence(b, b, shape=TINY),
    ):  # both
        assert result.verdict == "unproved", se.format_result(result)
        assert any("outside memory" in u for u in result.unproved)


@pytest.mark.parametrize("opcode", ["halt", "jump", "cond_jump"])
def test_dest_less_control_flow_is_an_error(opcode):
    p = _Prog()
    r = p.plus7()
    p._add(opcode, [], dest=False)
    b = p.store(r)
    with pytest.raises(se.EquivalenceError, match="no destination and is not a store"):
        _check(b)


def test_pause_is_a_no_op_for_the_final_memory():
    """A `pause` parks the core and writes nothing: a program with one is equivalent to the same
    program without (the per-yield execution contract emits it as an SSA op)."""
    paused = _Prog()
    r = paused.plus7()
    paused._add("pause", [], dest=False)
    b = paused.store(r)
    assert _check(b).verdict == "proved"


def test_nothing_to_compare_is_an_error():
    empty = {"ssa_ops": [], "vector_group_lanes": {}}
    with pytest.raises(se.EquivalenceError, match="no word would be compared"):
        se.check_equivalence(empty, empty, shape=TINY)


# ======================================================================

# main(): exit codes 0 proved, 1 counterexample, 2 not proved, 3 input error / checker error
# ======================================================================


def _main(tmp_path, a, b, *extra):
    pa, pb = tmp_path / "a.json", tmp_path / "b.json"
    pa.write_text(json.dumps(a))
    pb.write_text(json.dumps(b))
    return se.main([str(pa), str(pb), "--shape", *map(str, TINY), *extra])


def test_main_exit_codes(tmp_path):
    assert _main(tmp_path, _a(), _a()) == 0
    p = _Prog()
    assert _main(tmp_path, _a(), p.store(p.op("+", p.x, p.const(8)))) == 1
    p = _Prog()
    rare = p.store(p.op("select", p.op("==", p.x, p.const(0x12345)), p.op("+", p.x, p.const(8)), p.plus7()))
    assert _main(tmp_path, _a(), rare) == 2
    p = _Prog()
    r = p.plus7()
    _redefine(p, r, "+", [p.x, p.const(8)])
    assert _main(tmp_path, _a(), p.store(r)) == 3  # EquivalenceError
    p = _Prog()
    assert _main(tmp_path, _a(), p.store(p.op("frob", p.x))) == 3  # any other exception
    empty = {"ssa_ops": [], "vector_group_lanes": {}}
    assert _main(tmp_path, empty, empty) == 3


# ======================================================================

# Inequivalent pairs for the remaining opcodes
# ======================================================================


@pytest.mark.parametrize(
    "opcode,k_a,k_b", [("<", 1 << 29, 1 << 28), (">>", 3, 4), ("<<", 3, 4), ("//", 3, 5), ("%", 3, 5), ("cdiv", 3, 5)]
)
def test_inequivalent_pairs_for_each_opcode(opcode, k_a, k_b):
    def prog(k):
        p = _Prog()
        return p.store(p.op(opcode, p.x, p.const(k)))

    assert se.check_equivalence(prog(k_a), prog(k_a), shape=TINY).verdict == "proved"
    result = se.check_equivalence(prog(k_a), prog(k_b), shape=TINY)
    assert result.verdict == "counterexample", se.format_result(result)


# ======================================================================

# Real-emission mutants: lanes of vector groups, multiply_add / Mobius coefficients
# ======================================================================


def _groups(sched, read):
    """Vector groups of `sched`: read groups (the key has a definer) or write groups."""
    defined = {op["dest"].split("_")[0][1:] for op in sched["ssa_ops"] if op.get("dest")}
    return sorted((k for k in sched["vector_group_lanes"] if (k in defined) == read), key=int)


@pytest.mark.parametrize(
    "read", [True, False], ids=["read-group (gather address lanes)", "write-group (gathered lanes)"]
)
def test_swapped_lanes_of_a_vector_group_are_rejected(default, read):
    mutant = copy.deepcopy(default[1])
    key = _groups(mutant, read)[0]
    lanes = mutant["vector_group_lanes"][key]
    lanes[0], lanes[1] = lanes[1], lanes[0]
    result = se.check_equivalence(default[1], mutant, shape=SHAPE)
    assert result.verdict == "counterexample", se.format_result(result)


def _swap_constant_operand(sched, pick):
    """Replace operand 1 (a broadcast constant) of the first multiply_add `pick` accepts by
    another broadcast constant vector of the program."""
    mutant = copy.deepcopy(sched)
    ops = mutant["ssa_ops"]
    consts = {op["dest"]: op for op in ops if op["opcode"] == "vbroadcast"}
    vecs = [op["dest"] for op in ops if op["opcode"] == "vbroadcast"]
    for op in ops:
        if op["opcode"] == "multiply_add" and pick(op):
            cur = op["srcs"][1]["VReg"]["id"]
            other = next(d for d in vecs if int(d[1:].split("_")[0]) != cur)
            op["srcs"][1] = {"VReg": {"id": int(other[1:].split("_")[0]), "width": "vector"}}
            assert other in consts
            return mutant
    raise AssertionError("no multiply_add to mutate")


def test_wrong_multiply_add_coefficient_is_rejected(default):
    hash_fma = lambda op: (op.get("source_info") or {}).get("phase") == "hash"  # noqa: E731
    result = se.check_equivalence(default[1], _swap_constant_operand(default[1], hash_fma), shape=SHAPE)
    assert result.verdict == "counterexample", se.format_result(result)


def test_wrong_mobius_coefficient_is_rejected(tmp_path_factory):
    _, mobius = _build(tmp_path_factory, "mobius-mutant", cached_select="mobius")
    tree_fma = lambda op: (op.get("source_info") or {}).get("phase") == "tree_access"  # noqa: E731
    result = se.check_equivalence(mobius, _swap_constant_operand(mobius, tree_fma), shape=SHAPE)
    assert result.verdict == "counterexample", se.format_result(result)


# ======================================================================

# Review threads on #70 (second round): each a reproduced wrong verdict or crash
# ======================================================================


class _TreeProg(_Prog):
    """x = tree[0], an input word no program stores (so the programs below store freely)."""

    def __init__(self, layout=TINY_LAYOUT):
        self.ops = []
        self.layout = layout
        self.vp = self.const(layout.values_p)
        self.x = self.op("load", self.const(layout.forest_p))

    def store_at(self, value, addr):
        return self.store(value, addr=self.const(addr))


@pytest.mark.parametrize("bad", [2.9, True, "2", -1])
def test_recorded_shape_must_be_an_integer(bad):
    a = dict(_a(), run_options={"rounds": 2, "batch_size": 8, "forest_height": bad})
    b = dict(_a(), run_options={"rounds": 2, "batch_size": 8, "forest_height": 2})
    with pytest.raises(se.EquivalenceError, match="not a non-negative integer"):
        se.check_equivalence(a, b)


def test_load_bound_includes_reachable_header_words():
    # rounds = 2^30, so header word 0 is 2^30. A load reads word 0 only when x == 12345 (no
    # sample has it), word 1 otherwise; masking it with 0x3fffffff is not a no-op.
    shape = (1 << 30, 8, 2)
    layout = se.Layout.from_params(*shape)

    def prog(masked):
        p = _TreeProg(layout)
        v = p.op("load", p.op("-", p.const(1), p.op("==", p.x, p.const(12345))))
        if masked:
            v = p.op("&", v, p.const(0x3FFFFFFF))
        return p.store_at(v, layout.values_p)

    result = se.check_equivalence(prog(False), prog(True), shape=shape)
    assert result.verdict != "proved", se.format_result(result)


def test_value_dead_load_of_a_stored_word_is_audited():
    # values[1] := 0xffffffff; a value-dead quotient x // (values[x & 1] + 1): for odd x the
    # load reads the stored word and the divisor wraps to 0.
    def prog(extra):
        p = _TreeProg()
        p.store_at(p.op("+", p.x, p.const(7)), TINY_LAYOUT.values_p + 2)
        p.store_at(p.const(0xFFFFFFFF), TINY_LAYOUT.values_p + 1)
        if extra:
            v = p.op("load", p.op("+", p.vp, p.op("&", p.x, p.const(1))))
            p.op("//", p.x, p.op("+", v, p.const(1)))
        return {"ssa_ops": p.ops, "vector_group_lanes": {}}

    result = se.check_equivalence(prog(False), prog(True), shape=TINY)
    assert result.verdict == "unproved"
    assert any("may read a word the program stores" in u for u in result.unproved), result.unproved


@pytest.mark.parametrize("trap", ["load at mem_size", "divide by 0"])
def test_a_recorded_trap_is_not_proved_not_an_input_error(tmp_path, trap):
    p = _Prog()
    r = p.plus7()
    if trap == "load at mem_size":
        p.op("load", p.const(TINY_LAYOUT.mem_size))
    else:
        p.op("//", p.x, p.const(0))
    assert _main(tmp_path, _a(), p.store(r)) == 2


@pytest.mark.timeout(60)
def test_merge_never_makes_a_representative_reach_its_own_class():
    layout = TINY_LAYOUT
    terms = se.NormTerms(layout, layout.sample_images(8, 0))
    x = terms.mem(terms.const(layout.forest_p))
    m = terms._binop("&", x, terms.const(0x3FFFFFFF))
    sweeper = se.Sweeper(terms, 1000, 4000)
    for t in (x, m):
        sweeper.mask[t] = se.BOTH
    sweeper.merge(m, x)
    assert sweeper.find(m) == sweeper.find(x) == x  # m (which reads x) points to x, not the reverse
    assert sweeper._serialise((m,), deep=True) is not None
    # A cycle forced by hand is refused, not followed forever.
    cyclic = se.Sweeper(terms, 1000, 4000)
    for t in (x, m):
        cyclic.mask[t] = se.BOTH
    cyclic.parent[x] = m
    assert cyclic._serialise((m,), deep=True) is None


@pytest.mark.timeout(60)
def test_swapped_masked_and_unmasked_words_terminate():
    # A stores (m, x, m + 1, x + 1), B stores (x, m, x + 1, m + 1), m = x & 0x3fffffff, x an
    # input word: equal under the precondition (x < 2^30).
    def prog(order):
        p = _TreeProg()
        m = p.op("&", p.x, p.const(0x3FFFFFFF))
        vals = {"m": m, "x": p.x, "m1": p.op("+", m, p.const(1)), "x1": p.op("+", p.x, p.const(1))}
        for k, name in enumerate(order):
            p.store_at(vals[name], TINY_LAYOUT.values_p + 1 + k)
        return {"ssa_ops": p.ops, "vector_group_lanes": {}}

    result = se.check_equivalence(prog(["m", "x", "m1", "x1"]), prog(["x", "m", "x1", "m1"]), shape=TINY)
    assert result.verdict == "proved", se.format_result(result)


def test_memory_order_failure_is_not_a_counterexample():
    # Both store 7 to an initially zero word; A then loads it and copies it to an output, B
    # writes 7 there directly. The model reads initial memory (0), so a "witness" 0 vs 7 would
    # be false: the result is NOT PROVED with the memory-order reason first.
    word = TINY_LAYOUT.mem_size - 1

    def prog(copy):
        p = _TreeProg()
        p.store_at(p.op("+", p.x, p.const(7)), TINY_LAYOUT.values_p)
        addr = p.const(word)
        p.store(p.const(7), addr=addr)
        out = p.op("load", addr) if copy else p.const(7)
        return p.store_at(out, TINY_LAYOUT.values_p + 2)

    result = se.check_equivalence(prog(True), prog(False), shape=TINY)
    assert result.verdict == "unproved" and result.difference is None
    assert "not ordered before the store" in result.unproved[0]


def test_unreadable_input_json_is_an_input_error(tmp_path):
    missing = tmp_path / "missing.json"
    bad = tmp_path / "bad.json"
    bad.write_text("{not json")
    for path in (missing, bad):
        assert se.main([str(path), str(path), "--shape", *map(str, TINY)]) == 3


def test_contiguous_adjusted_copy_requires_every_word_and_the_same_mask():
    t, layout = _terms()
    memory = se._TemporalMemory(t)
    src, dest, mask = layout.forest_p, layout.values_p, 37

    def adjusted(address, key):
        return t.binop("^", t.mem(address), t.const(key))

    index = t.binop("&", t.mem(t.const(src)), t.const(3))
    lookup = t.add(t.const(dest), index)
    expected = adjusted(t.add(t.const(src), index), mask)
    for i in range(4):
        memory.store(t.const(dest + i), adjusted(t.const(src + i), mask))
    assert memory.load(lookup) == expected
    # A covering overwrite, one different source offset or one absent entry
    # must not be silently treated as an immutable translation.
    memory.store(t.const(dest + 1), adjusted(t.const(src + 1), mask + 1))
    assert memory.load(lookup) != expected
    memory.store(t.const(dest + 1), adjusted(t.const(src + 2), mask))
    assert memory.load(lookup) != expected
    del memory.words[dest + 1]
    assert memory.load(lookup) != expected


def test_temporal_affine_table_requires_every_possible_word():
    t, layout = _terms()
    memory = se._TemporalMemory(t)
    src = t.mem(t.const(layout.forest_p))
    bit = t.binop("&", src, t.const(1))
    a = t.linear(layout.values_p, [(bit, 2)])
    b = t.linear(layout.values_p + 1, [(bit, 2)])
    for off, value in ((0, 51), (1, 51), (2, 90), (3, 90)):
        memory.store(t.const(layout.values_p + off), t.const(value))
    assert memory.load(a) == memory.load(b)
    changed = t.const(19)
    memory.store(t.const(layout.values_p + 3), changed)
    assert memory.load(a) != memory.load(b)
    del memory.words[layout.values_p + 2]
    assert memory.covered_affine_words(t.defs[a]) is None

    # A negative coefficient can wrap. An address outside the overlay must
    # retain its original-memory case even if the other arm was written.
    wraps = t.linear(0, [(bit, -1)])
    memory.store(t.const(0), t.const(1))
    assert memory.covered_affine_words(t.defs[wraps]) is None


def test_strided_field_requires_complete_affine_immutable_sources():
    layout = se.Layout.from_params(4, 32, 2)
    t = se.NormTerms(layout, layout.sample_images(8, 0))
    memory = se._TemporalMemory(t)
    src, dest = layout.forest_p, layout.values_p
    index = t.binop("&", t.mem(t.const(src)), t.const(3))
    lookup = t.linear(dest, [(index, 3)])
    expected = t.binop("^", t.mem(t.linear(src, [(index, 2)])), t.const(37))

    def entry(i, source, mask=37):
        memory.store(t.const(dest + 3 * i), t.binop("^", t.mem(t.const(source)), t.const(mask)))

    for i in range(4):
        entry(i, src + 2 * i)
    assert memory.strided_source(lookup) == expected
    entry(2, src + 5)
    assert memory.strided_source(lookup) is None
    entry(2, src + 4, mask=2)
    assert memory.strided_source(lookup) is None
    del memory.words[dest + 6]
    assert memory.strided_source(lookup) is None


def test_boolean_record_field_checks_every_physical_word():
    layout = se.Layout.from_params(4, 32, 4)
    t = se.NormTerms(layout, layout.sample_images(8, 0))
    memory = se._TemporalMemory(t)
    src = layout.forest_p + 8
    dest = layout.indices_p
    bits = [t.binop("&", t.mem(t.const(src + i)), t.const(1)) for i in range(2)]
    address = t.linear(dest, list(zip(bits, [15, 3])))
    expected = t.xor([t.mem(t.linear(src, list(zip(bits, [4, -1]))), record=False), t.const(21)])

    def write(offset, source, mask=21):
        value = t.xor([t.mem(t.const(source), record=False), t.const(mask)])
        memory.store(t.const(dest + offset), value)

    for i in range(2):
        for j in range(2):
            write(15 * i + 3 * j, src + 4 * i - j)
    assert memory.strided_source(address) is None
    assert memory.boolean_field_source(address) == expected
    assert memory.load(address) == expected

    # A nonlinear fourth corner, a changed mask, and an uncovered word must each fail.
    write(18, src + 2)
    assert memory.boolean_field_source(address) is None
    write(18, src + 3, 20)
    assert memory.boolean_field_source(address) is None
    del memory.words[dest + 18]
    assert memory.boolean_field_source(address) is None


def test_unplaced_output_stores_cannot_disappear_from_the_proof():
    def program(value):
        ops = [_op(0, "load", "v1_s", [6]), _op(1, "store", None, [(1,), value])]
        for op in ops:
            op["cycle"] = -1
        return {"ssa_ops": ops, "vector_group_lanes": {}}

    a, b = program(11), program(12)
    for check in (se.check_equivalence, se.check_temporal_equivalence):
        with pytest.raises(se.EquivalenceError, match="placement is ambiguous"):
            check(a, b, shape=(2, 8, 2))
    with pytest.raises(ValueError, match="placement is ambiguous"):
        dataflow_check([], a)
    for sched in (a, b):
        sched["ssa_ops"][0]["cycle"] = None
    for check in (se.check_equivalence, se.check_temporal_equivalence):
        with pytest.raises(se.EquivalenceError, match="placement is ambiguous"):
            check(a, b, shape=(2, 8, 2))
    with pytest.raises(ValueError, match="placement is ambiguous"):
        dataflow_check([], a)
    a["ssa_placement"] = b["ssa_placement"] = "unplaced"
    options = {"shape": (2, 8, 2), "samples": 2, "node_budget": 0}
    assert se.check_equivalence(a, b, **options).verdict == "counterexample"
    assert [result.verdict for result in se.check_temporal_equivalence(a, b, **options)] == ["counterexample"] * 2
    assert [result.verdict for result in se.check_temporal_equivalence(a, a, **options)] == ["proved"] * 2
    assert [op["cycle"] for op in a["ssa_ops"]] == [None, -1]
    a["ssa_ops"][0]["cycle"] = 0
    with pytest.raises(se.EquivalenceError, match="assigned or invalid cycle"):
        se.well_formed(a, "mixed")


def test_native_emit_only_declares_source_order_for_verification(tmp_path):
    from scheduler_rs import build_tick_tock_kernel_ssa

    path = tmp_path / "unplaced.json"
    build_tick_tock_kernel_ssa(
        forest_height=4,
        n_nodes=31,
        batch_size=8,
        rounds=2,
        greedy_barriers="none",
        emit_only=True,
        output_json=str(path),
    )
    source = json.loads(path.read_text())
    assert source["ssa_placement"] == "unplaced"
    assert source["run_options"]["n_nodes"] == 31
    assert source["ssa_ops"] and all(op["cycle"] == -1 for op in source["ssa_ops"])
    assert len(se.well_formed(source, "native source")["ssa_ops"]) == len(source["ssa_ops"])


def test_temporal_select_can_move_before_reads_of_the_same_initial_image():
    layout = se.Layout.from_params(4, 32, 2)
    terms = se.NormTerms(layout, layout.sample_images(8, 0), temporal_memory=True)
    memory = se._TemporalMemory(terms)
    src = layout.forest_p
    bit = terms.binop("&", terms.mem(terms.const(layout.values_p)), terms.const(1))
    a, b = terms.const(src), terms.const(src + 1)
    address = terms.sel(bit, a, b)
    expected = terms.mem(address, record=False)
    assert terms.select(bit, memory.load(a), memory.load(b)) == expected

    # An intervening write changes one arm's source. It must stay visible
    # even when the other arm still reads the initial image.
    memory.store(b, terms.const(97))
    rewritten = terms.select(bit, memory.load(a), memory.load(b))
    assert terms.defs[rewritten] == ("sel", bit, terms.mem(a), terms.const(97))
    assert rewritten != expected


def test_repeated_selector_in_priority_overwrite():
    terms, layout = _terms()
    first, second, independent = [terms.mem(terms.const(layout.values_p + i)) for i in range(3)]
    ff, tf, ft, tt = [terms.const(value) for value in (100, 1, 252, 8)]
    low = terms.sel(first, tf, ff)
    prior = terms.sel(second, ft, low)
    selected = terms.sel(second, terms.sel(first, tt, prior), prior)
    assert selected == terms.sel(second, terms.sel(first, tt, ft), low)
    assert selected != terms.sel(second, terms.sel(independent, tt, ft), low)
