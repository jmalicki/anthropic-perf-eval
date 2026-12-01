from solver.count_bounds.boundary_choice import (
    BoundaryProblem,
    IssueCharge,
    IssuePath,
    RegionChoice,
    minimum_horizon,
    solve_boundary,
)
from solver.count_bounds.providers import Port, Work


def example():
    lazy = Port("hash", "lazy")
    true = Port("hash", "true")
    raw = Port("leaf", "raw")
    mixed = Port("mix", "canonical")
    choices = (
        RegionChoice("prefix", ("D8",), (true,), (raw,)),
        RegionChoice("suffix", ("D9",), (true, raw), (mixed,)),
        RegionChoice("fused", ("D8", "D9"), (true,), (mixed,)),
        RegionChoice("convert", (), (lazy,), (true,)),
    )
    charges = (
        IssueCharge("setup", ("prefix", "suffix", "fused"), "same reaching setup issue"),
        IssueCharge("both", (), "two-part seam setup", (("prefix", "suffix"),)),
        IssueCharge("conversion", ("convert",), "native XOR"),
    )
    paths = (
        IssuePath("one", Work(), {"setup": Work(load=2), "both": Work(flow=2), "conversion": Work(valu=1)}),
        IssuePath("two", Work(), {"setup": Work(load=1), "both": Work(flow=2), "conversion": Work(valu=2)}),
    )
    return BoundaryProblem((("D8", "D9"),), (lazy,), (mixed,), choices, charges, paths)


def test_boundary_hides_internal_port_and_charges_shared_xor_once():
    result = solve_boundary(example(), 1)
    assert result["selected"] == ("fused", "convert")
    assert result["issue_charges"] == ("setup", "conversion")
    assert result["issue_totals"]["two"] == {"alu": 0, "valu": 2, "load": 1, "store": 0, "flow": 0}
    assert {row["value"] for row in result["external_ports"]} == {"hash", "mix"}

    result = solve_boundary(example(), 2, forbid=("fused",))
    assert result["selected"] == ("prefix", "suffix", "convert")
    assert {row["value"] for row in result["external_ports"]} == {"hash", "leaf", "mix"}
    assert result["issue_totals"]["one"]["load"] == 2
    assert result["issue_totals"]["one"]["flow"] == 2


def test_infeasible_core_names_only_the_blocking_policy_and_engine():
    result = solve_boundary(example(), 1, forbid=("fused",))
    assert result == {"status": "INFEASIBLE", "assumption_core": ["capacity:flow", "forbid:fused"]}
    assert minimum_horizon(example(), 1, 10, forbid=("fused",))["count_floor"] == 2


def test_retained_setup_can_be_reactivated_by_a_new_donor_consumer():
    from scripts.research.stage1_complementary_boundaries import activation_patterns

    # Setup is live when both owners are native, or when both are donated.
    assert activation_patterns(0b1001, 4) == ((0, 3), (3, 0))
    assert activation_patterns(0b1010, 4) == ((1, 0),)


def test_scalar_xor_uses_the_same_bundle_snapshot_for_overlapping_operands():
    from scripts.research.stage1_complementary_boundaries import scalar_xor_instructions
    from upstream.tests.frozen_problem import DebugInfo, Machine

    vector = ("^", 4, 0, 8)
    expanded = scalar_xor_instructions(vector)
    machines = [Machine([], [], DebugInfo({})) for _ in range(2)]
    for machine, engine, slots in zip(machines, ("valu", "alu"), ([vector], expanded), strict=True):
        core = machine.cores[0]
        core.scratch[:16] = list(range(16))
        machine.step({engine: slots}, core)
    assert machines[0].cores[0].scratch == machines[1].cores[0].scratch


def test_certified_startup_row_applies_to_fixed_binding_as_pooled_arithmetic():
    result = solve_boundary(example(), 1, startup_arithmetic_limits={"one": 8, "two": 15})
    assert result == {"status": "INFEASIBLE", "assumption_core": ["capacity:startup-arith"]}
