"""Memory contract (solver/memory_contract, docs/EXECUTION_CONTRACT.md).

Two instances: a toy two-region problem declared here (the generic layer is not shaped by the
benchmark), and the benchmark, whose kernels are the archived native 897 witness
(docs/research/897-witness, values-only, 16 rounds) with a few bundles appended after its final
pause, so no build is needed."""

import gzip
import json
import random
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import generate_ssa_kernel  # noqa: E402
import problem  # noqa: E402
from solver.memory_contract import (  # noqa: E402
    MAY_OVERWRITE, MUST_EQUAL, PRESERVED, ContractViolation, MemoryContract, ProblemInstance, RegionDecl, Rule,
    register, run_and_check,
)
from solver.memory_contract.benchmark import observe_indices, shape  # noqa: E402

# ============================================================================ toy instance ====


class ToyIncrement(ProblemInstance):
    """Eight input words at 0 and eight output words at 8: out[i] = in[i] + 1. One layout."""

    name = "toy-increment"
    regions = (RegionDecl("src", input=True), RegionDecl("dst", input=False, output="src + 1"))
    layouts = ("flat",)
    presets = {"strict": {"src": Rule(PRESERVED, restore_allowed=False), "dst": MUST_EQUAL},
               "borrow": {"src": PRESERVED, "dst": MUST_EQUAL},
               "scratch-src": {"src": MAY_OVERWRITE, "dst": MUST_EQUAL}}
    default_preset = "strict"
    preconditions = {"src-below": "every src word is below a bound", "src-sorted": "named only"}
    enforced_preconditions = ("src-below",)

    def resolve_precondition(self, name, shape):
        return {"bound": shape.get("bound", 2**16)}

    def check_precondition(self, name, value, layout, entry):
        high = [w for w in entry[:8] if w >= value["bound"]]
        return f"src words {high} are not below {value['bound']}" if high else None

    def ranges(self, layout, entry):
        return {"src": range(0, 8), "dst": range(8, 16)}

    def entry(self, layout, seed, shape):
        rng = random.Random(seed)
        return [rng.getrandbits(16) for _ in range(8)] + [0] * 8

    def reference(self, layout, entry, shape):
        return entry[:8] + [(w + 1) % 2**32 for w in entry[:8]]

    def execute(self, layout, entry, instrs, *, scratch_size=None, max_steps=1_000_000):
        machine = problem.Machine(entry, list(instrs), problem.DebugInfo(scratch_map={}))
        machine.enable_pause = machine.enable_debug = False
        written, store = set(), machine.store

        def track(core, *slot):
            store(core, *slot)
            written.update(machine.mem_write)
        machine.store = track
        machine.run()
        return machine.mem, written


TOY = register(ToyIncrement())
SRC, DST, ONE, IN, OUT = 100, 101, 102, 200, 210


def toy_kernel(clobber=False, restore=False):
    k = [{"load": [("const", SRC, 0), ("const", DST, 8)]},
         {"load": [("const", ONE, 1), ("vload", IN, SRC)]},
         {"valu": [("vbroadcast", 220, ONE)]},
         {"valu": [("+", OUT, IN, 220)]},
         {"store": [("vstore", DST, OUT)]}]
    if clobber:
        k.append({"store": [("vstore", SRC, OUT)]})
    if restore:
        k.append({"store": [("vstore", SRC, IN)]})
    return k


def toy(instrs, spec):
    return run_and_check(instrs, MemoryContract.parse(spec, problem=TOY.name), shape={})


def test_toy_instance_uses_the_same_validator():
    assert toy(toy_kernel(), None)["ok"]
    assert toy(toy_kernel(), None)["satisfies"] == ["strict", "borrow", "scratch-src"]
    clobbered = toy(toy_kernel(clobber=True), None)
    assert not clobbered["ok"] and "src: 8 of 8 words changed" in clobbered["violations"][0]
    assert toy(toy_kernel(clobber=True), "scratch-src")["ok"]
    assert toy(toy_kernel(clobber=True), "scratch-src")["satisfies"] == ["scratch-src"]


def test_toy_restore_needs_restore_allowed():
    restored = toy_kernel(clobber=True, restore=True)
    strict = toy(restored, "strict")
    assert not strict["ok"] and "allows no restored borrow" in strict["violations"][0]
    assert toy(restored, "borrow")["ok"]
    assert toy(restored, "strict,src=preserved")["ok"]  # the same rule spelled as an override


def test_toy_wrong_output_is_reported():
    wrong = toy_kernel()[:-1] + [{"store": [("vstore", DST, IN)]}]
    report = toy(wrong, None)
    assert not report["ok"] and "dst: 8 of 8 words differ from the reference" in report["violations"][0]


def test_toy_contract_api_and_records():
    c = MemoryContract.parse("scratch-src", problem=TOY.name)
    assert c.may_write("src") and c.may_write("dst")
    assert not MemoryContract.parse(None, problem=TOY.name).may_borrow("src")
    assert MemoryContract.parse(c.to_json()) == c  # the record names its problem
    with pytest.raises(ValueError, match="unknown memory region 'tree'"):
        c.may_write("tree")
    with pytest.raises(ValueError, match="not an output"):
        MemoryContract.parse("strict,src=must-equal", problem=TOY.name)


def test_toy_precondition_refuses_entries_outside_it():
    declared = MemoryContract.parse("strict,pre=src-below", problem=TOY.name)
    assert toy(toy_kernel(), declared.resolve({}).name)["ok"] is False  # the name alone has no value
    assert run_and_check(toy_kernel(), declared.resolve({}), shape={})["ok"]  # 16-bit words < 2^16
    tight = declared.resolve({"bound": 100})
    report = run_and_check(toy_kernel(), tight, shape={})
    assert not report["ok"] and all("refused" in s for s in report["samples"])
    assert "precondition src-below violated on flat: src words" in report["violations"][0]
    with pytest.raises(ValueError, match="named but not enforced"):
        MemoryContract.parse("strict,pre=src-sorted", problem=TOY.name)
    with pytest.raises(ValueError, match="the contract declares"):
        tight.resolve({"bound": 7})  # never relabelled to another value


# ============================================================================ benchmark ====

WITNESS = ROOT / "docs/research/897-witness/kernel.json.gz"
SHAPE = shape(10, 256, 16)
HEADER_WORD = 3  # forest_height in both layouts
A, V, SAVE = 1500, 1501, 1502  # scratch words free after the kernel's last bundle


def witness():
    data = json.loads(gzip.decompress(WITNESS.read_bytes()))
    return [{e: [tuple(op) for op in ops] for e, ops in b.items()} for b in data["instrs"]]


def writes_header(restore: bool):
    """The witness, then a store of 999 into header word 3; with restore, the entry value is
    saved first and stored back afterwards (a borrow)."""
    tail = [{"load": [("const", A, HEADER_WORD), ("const", V, 999)]}]
    if restore:
        tail.append({"load": [("load", SAVE, A)]})
    tail.append({"store": [("store", A, V)]})
    if restore:
        tail.append({"store": [("store", A, SAVE)]})
    return witness() + tail


def check(instrs, spec):
    return run_and_check(instrs, observe_indices(MemoryContract.parse(spec), True), shape=SHAPE)


def test_default_and_legacy_are_frame_preserving():
    default = MemoryContract.parse(None)
    assert default == MemoryContract.preset("frame-preserving") == MemoryContract.from_record({})
    assert default.problem == "tree-hash" and default.name == "frame-preserving"
    assert default.preserved_regions() == ("header", "tree")
    assert default.output_regions() == ("values",)
    assert default.layouts == ("frozen7", "local8")


def test_graded_and_overrides_round_trip():
    assert MemoryContract.parse("graded").preserved_regions() == ()
    custom = MemoryContract.parse("frame-preserving,tree=may-overwrite,layouts=frozen7")
    assert custom.rule("tree").final == MAY_OVERWRITE and custom.layouts == ("frozen7",)
    assert custom.name == "frame-preserving,tree=may-overwrite,layouts=frozen7"
    assert MemoryContract.parse(custom.to_json()) == custom
    assert MemoryContract.parse(custom.name) == custom
    # the record written by the first version of this field ({"regions": {name: mode}})
    old = {"preset": "frame-preserving", "regions": {"header": "preserved", "tree": "may-overwrite",
                                                       "indices": "may-overwrite", "extra_room": "may-overwrite"}}
    assert MemoryContract.parse(old).rule("tree").final == MAY_OVERWRITE


def test_typos_are_errors_never_fallbacks():
    for bad in ({"preset": "frame-preservng"}, {"regions": {"stack": "preserved"}},
                {"problem": "no-such-problem"}):
        with pytest.raises(ValueError):
            MemoryContract.parse(bad)
    for bad in ("frame-preservng", "graded,values=preserved-ish", "graded,stack=preserved", "graded,tree"):
        with pytest.raises(ValueError):
            MemoryContract.parse(bad)
    # a misspelt key must not silently drop a stricter override
    with pytest.raises(ValueError, match="unknown record keys"):
        MemoryContract.parse({"preset": "graded", "regoins": {"tree": "preserved"}})
    with pytest.raises(ValueError, match="restore_allowed must be true or false"):
        MemoryContract.parse({"regions": {"header": {"final": "preserved", "restore_allowed": "false"}}})


def test_an_output_cannot_be_weakened():
    for bad in ("graded,values=may-overwrite", "frame-preserving,values=preserved"):
        with pytest.raises(ValueError, match="must be must-equal"):
            MemoryContract.parse(bad)
    with pytest.raises(ValueError, match="must be must-equal"):
        MemoryContract.parse("strict,dst=may-overwrite", problem=TOY.name)
    # the index array is a conditional output: unobserved under values-only, so it may take another rule
    assert MemoryContract.parse("graded,indices=preserved").rule("indices").final == PRESERVED


def test_full_output_makes_the_indices_an_output():
    strict = MemoryContract.parse("frame-preserving,indices=preserved")
    assert not strict.may_write("indices")
    assert observe_indices(strict, values_only=False).rule("indices").final == MUST_EQUAL


def test_require_write_names_the_region_and_the_contract():
    with pytest.raises(ContractViolation, match=r"header region.*'frame-preserving'"):
        MemoryContract.parse(None).require_write("header", what="a header spill")
    MemoryContract.parse("graded").require_write("header")


def test_native_witness_is_frame_preserving_on_both_layouts():
    report = check(witness(), None)
    assert report["ok"], report["violations"]
    assert report["satisfies"] == ["frame-preserving", "graded"]
    assert {s["layout"] for s in report["samples"]} == {"frozen7", "local8"}
    for s in report["samples"]:
        assert s["effects"]["header"]["written"] == s["effects"]["tree"]["written"] == 0


def test_header_write_rejected_under_frame_preserving_accepted_and_labelled_under_graded():
    instrs = writes_header(restore=False)
    framed = check(instrs, "frame-preserving")
    assert not framed["ok"]
    assert all("header: 1 of" in v for v in framed["violations"]) and len(framed["violations"]) == 4
    graded = check(instrs, "graded")
    assert graded["ok"] and graded["satisfies"] == ["graded"]


def test_restore_on_every_path_passes_preserved():
    report = check(writes_header(restore=True), "frame-preserving")
    assert report["ok"], report["violations"]
    assert report["satisfies"] == ["frame-preserving", "graded"]
    header = report["samples"][0]["effects"]["header"]
    assert header["written"] == 1 and header["changed"] == 0
    assert not check(writes_header(restore=True), "frame-preserving,header=preserved/no-restore")["ok"]


def save(tmp_path, instrs, contract=None):
    path = tmp_path / "kernel.json"
    generate_ssa_kernel.save_kernel_to_json(instrs, str(path), 10, 256, 16, 123, values_only=True,
                                            memory_contract=contract)
    return path


def test_default_saved_kernel_has_no_field_and_graded_records_it(tmp_path):
    assert "memory_contract" not in json.loads(save(tmp_path, witness()).read_text())
    recorded = json.loads(save(tmp_path, witness(), "graded").read_text())["memory_contract"]
    assert MemoryContract.parse(recorded) == MemoryContract.preset("graded")


def test_validate_only_enforces_the_recorded_contract(tmp_path):
    instrs = writes_header(restore=False)

    def run(path, **kw):
        return generate_ssa_kernel.run_validate_only(str(path), 10, 256, 16, 123, **kw)
    legacy = save(tmp_path, instrs)  # no field: read as frame-preserving
    assert run(legacy) == 1
    assert run(legacy, memory_contract="graded") == 0  # an explicit flag overrides the file
    assert run(save(tmp_path, instrs, "graded")) == 0
    assert run(save(tmp_path, witness())) == 0


def test_plan_build_options_may_be_null():
    from kernel_build_args import resolve_memory_contract

    assert resolve_memory_contract(None, {"build_options": None}) == MemoryContract.parse(None)


PUBLIC = ROOT / "artifacts/public-kernels"


@pytest.mark.parametrize("name", ["880", "864", "865", "861"])
def test_public_kernel_is_reported_with_the_regions_it_modifies(name):
    path = PUBLIC / f"{name}.kernel.json"
    if not path.exists():
        pytest.skip(f"{path} not cached (docs/research/public-kernels/README.md)")
    from scripts.memory_contract_report import report

    result = report(path, "frame-preserving", "frozen7")
    assert not result["ok"]
    assert result["satisfies"] == ["graded"]
    effects = result["samples"][0]["effects"]
    assert effects["header"]["changed"] > 0 and effects["tree"]["changed"] > 0


# ---------------------------------------------------------------- Stage 1 legality (binding) ----

def test_binding_rejects_a_store_into_a_preserved_region():
    """Packet records live in consumed index memory (values-only): legal under the default
    frame-preserving contract, rejected before scheduling once the contract preserves the indices,
    with an error naming the region and the contract."""
    from kernel_build_args import args_to_build_kwargs
    from scheduler_rs import build_tick_tock_kernel_ssa
    from solver.count_bounds.record_layouts import propose
    from tests.test_packet_records import _options

    options = _options(3, 136)
    _, recipes = propose(options, depth_filter=3)[3]
    recipe = recipes[sorted(recipes)[0]]
    _, stats = build_tick_tock_kernel_ssa(**(args_to_build_kwargs(**(options | recipe)) | {"verbose": False}))
    assert not stats["budget_exceeded"]
    strict = options | recipe | {"memory_contract": "frame-preserving,indices=preserved"}
    with pytest.raises(Exception, match=r"indices region, which memory contract 'frame-preserving,indices=preserved'"):
        build_tick_tock_kernel_ssa(**(args_to_build_kwargs(**strict) | {"verbose": False}))
    graded = options | recipe | {"memory_contract": "graded"}
    build_tick_tock_kernel_ssa(**(args_to_build_kwargs(**graded) | {"verbose": False}))


# ---------------------------------------------------------------- header-matches-shape ----

def test_header_shape_declared_and_matching_passes():
    from solver.memory_contract.benchmark import header_shape

    assert header_shape(MemoryContract.parse(None)) is None  # default: nothing declared
    declared = MemoryContract.parse("frame-preserving,pre=header-matches-shape").resolve(SHAPE)
    assert header_shape(declared) == {"rounds": 16, "n_nodes": 2047, "batch_size": 256, "forest_height": 10}
    report = run_and_check(witness(), observe_indices(declared, True), shape=SHAPE)
    assert report["ok"], report["violations"]


def test_header_shape_declared_for_another_shape_is_refused(tmp_path):
    declared = MemoryContract.parse("frame-preserving,pre=header-matches-shape").resolve(shape(10, 128, 16))
    report = run_and_check(witness(), observe_indices(declared, True), shape=SHAPE)
    assert not report["ok"] and len(report["samples"]) == 4 and all("refused" in s for s in report["samples"])
    assert all("expected header words 0-3" in v and "'batch_size': 128" in v and "[16, 2047, 256, 10]" in v
               for v in report["violations"])
    assert {v.split()[0] for v in report["violations"]} == {"frozen7", "local8"}
    # --validate-only refuses before running the kernel at all
    path = save(tmp_path, witness(), declared)
    assert json.loads(path.read_text())["memory_contract"]["preconditions"]["header-matches-shape"]["batch_size"] == 128
    assert generate_ssa_kernel.run_validate_only(str(path), 10, 256, 16, 123) == 1
    # an explicit contract cannot bypass the saved precondition (it used to resolve to 256 and pass)
    for spec in ("frame-preserving,pre=header-matches-shape", "graded", "frame-preserving"):
        assert generate_ssa_kernel.run_validate_only(str(path), 10, 256, 16, 123, memory_contract=spec) == 1, spec
    matching = MemoryContract.parse("frame-preserving,pre=header-matches-shape").resolve(SHAPE)
    ok = save(tmp_path, witness(), matching)
    assert generate_ssa_kernel.run_validate_only(str(ok), 10, 256, 16, 123, memory_contract="graded") == 0
    with pytest.raises(ValueError, match="the kernel was built for"):
        matching.with_declared(declared)
    # a hand-edited record with a null value is refused, never filled from the validated shape
    record = json.loads(ok.read_text())
    record["memory_contract"]["preconditions"]["header-matches-shape"] = None
    ok.write_text(json.dumps(record))
    for spec in (None, "graded"):
        assert generate_ssa_kernel.run_validate_only(str(ok), 10, 256, 16, 123, memory_contract=spec) == 1


def test_reduced_build_declares_its_own_shape():
    from kernel_build_args import args_to_build_kwargs

    kwargs = args_to_build_kwargs(None, forest_height=3, batch_size=32, rounds=4, use_greedy=True, use_git_sha=False,
                                  memory_contract="frame-preserving,pre=header-matches-shape")
    recorded = json.loads(kwargs["run_options_json"])["memory_contract"]["preconditions"]["header-matches-shape"]
    assert recorded == {"rounds": 4, "n_nodes": 15, "batch_size": 32, "forest_height": 3}
    assert json.loads(kwargs["memory_contract"])["preconditions"]["header-matches-shape"] == recorded
    default = args_to_build_kwargs(None, forest_height=3, batch_size=32, rounds=4, use_greedy=True, use_git_sha=False)
    assert "preconditions" not in json.loads(default["run_options_json"])["memory_contract"]


def test_binding_builds_a_declared_reduced_kernel_and_rejects_a_mismatched_record():
    from kernel_build_args import args_to_build_kwargs
    from scheduler_rs import build_tick_tock_kernel_ssa

    options = dict(forest_height=3, batch_size=32, rounds=4, use_greedy=True, use_git_sha=False,
                   memory_contract="frame-preserving,pre=header-matches-shape")
    kwargs = args_to_build_kwargs(None, **options) | {"verbose": False}
    instrs, _ = build_tick_tock_kernel_ssa(**kwargs)
    declared = MemoryContract.parse(json.loads(kwargs["run_options_json"])["memory_contract"])
    assert run_and_check(instrs, observe_indices(declared, True), shape=shape(3, 32, 4))["ok"]
    mismatched = json.loads(kwargs["memory_contract"])
    mismatched["preconditions"]["header-matches-shape"]["batch_size"] = 256
    with pytest.raises(ValueError, match="but this build is"):
        build_tick_tock_kernel_ssa(**(kwargs | {"memory_contract": json.dumps(mismatched)}))


# ---------------------------------------------------------------- extra room per layout ----


def writes_extra_room():
    """The witness, then a store of 999 into the first word after the values, addressed from header
    word 6 (inp_values_p) + batch_size, as a kernel would."""
    P, OFF, Q = 1503, 1504, 1505
    return witness() + [
        {"load": [("const", A, 6), ("const", OFF, 256)]},
        {"load": [("load", P, A), ("const", V, 999)]},
        {"alu": [("+", Q, P, OFF)]},
        {"store": [("store", Q, V)]},
    ]


def test_extra_room_is_empty_on_frozen7():
    from solver.memory_contract.benchmark import BENCHMARK

    sizes = {}
    for layout in BENCHMARK.layouts:
        entry = BENCHMARK.entry(layout, 123, SHAPE)
        sizes[layout] = (len(entry), len(BENCHMARK.ranges(layout, entry)["extra_room"]))
        assert bool(sizes[layout][1]) == BENCHMARK.region_exists("extra_room", layout)
    assert sizes["frozen7"] == (2566, 0) and sizes["local8"][1] > 0


def test_extra_room_is_refused_on_frozen7_and_allowed_on_local8():
    both = MemoryContract.parse(None)
    assert both.absent_on("extra_room") == ("frozen7",)
    assert not both.may_write("extra_room") and not both.may_borrow("extra_room")
    with pytest.raises(ContractViolation, match="no words on layout frozen7"):
        both.require_write("extra_room", what="a constant table")
    assert both.to_json()["absent_regions"] == {"extra_room": ["frozen7"]}
    local = MemoryContract.parse("frame-preserving,layouts=local8")
    assert local.may_write("extra_room") and "absent_regions" not in local.to_json()
    local.require_write("extra_room")
    # a stale record (absent regions that do not follow from its layouts) is refused
    with pytest.raises(ValueError, match="absent_regions"):
        MemoryContract.parse({**local.to_json(), "absent_regions": {"extra_room": ["frozen7"]}})
    # the validator: the store lands outside the frozen7 image, and is fine on local8
    framed = run_and_check(writes_extra_room(), observe_indices(both, True), shape=SHAPE)
    assert not framed["ok"] and any("frozen7" in v and "execution failed" in v for v in framed["violations"])
    report = run_and_check(writes_extra_room(), observe_indices(local, True), shape=SHAPE)
    assert report["ok"], report["violations"]
    assert report["samples"][0]["effects"]["extra_room"]["changed"] == 1


def test_binding_rejects_a_record_with_stale_absent_regions():
    from kernel_build_args import args_to_build_kwargs
    from scheduler_rs import build_tick_tock_kernel_ssa

    kwargs = args_to_build_kwargs(None, forest_height=3, batch_size=16, rounds=2, use_greedy=True, use_git_sha=False)
    record = json.loads(kwargs["memory_contract"])
    assert record["absent_regions"] == {"extra_room": ["frozen7"]}
    record["absent_regions"] = {}
    with pytest.raises(ValueError, match="absent regions"):
        build_tick_tock_kernel_ssa(**(kwargs | {"verbose": False, "memory_contract": json.dumps(record)}))
