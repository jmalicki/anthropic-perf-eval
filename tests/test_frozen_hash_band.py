import json
import os
from pathlib import Path
from random import Random

import pytest

from scripts.research.frozen_hash_band import (
    MASK, _geometry, bind, discover, install, scalar_eval, spec, study, verify_recorded_plan,
)
from upstream.tests import frozen_problem as machine


def test_every_spec_association_against_frozen_hash():
    rng = Random(371)
    c5 = machine.HASH_STAGES[-1][1]
    for mode in ("lazy", "true-after", "true-after-lazy-bit", "true-before", "fused-child"):
        for association in range(3):
            nodes = spec(mode, association)
            for x in [0, 1, MASK, 1 << 31, *(rng.getrandbits(32) for _ in range(128))]:
                state = {"input": x}
                for name, (op, *args) in nodes.items():
                    state[name] = scalar_eval(
                        op, [state[arg] if isinstance(arg, str) else arg for arg in args],
                    )
                true = machine.myhash(x)
                if mode == "fused-child":
                    assert state["e"] ^ state["u"] ^ c5 == true
                    assert state["mask"] == (true & 1) << machine.HASH_STAGES[-1][-1]
                    continue
                result = state["repair"] if mode.startswith("true-after") else state["hash"]
                assert result == (true ^ c5 if mode == "lazy" else true)
                lazy_bit = mode in {"lazy", "true-after-lazy-bit"}
                assert state["bit"] == ((true ^ (c5 if lazy_bit else 0)) & 1)


@pytest.fixture(scope="module")
def public_tape():
    path = os.environ.get("PUBLIC_880_TAPE")
    if not path:
        pytest.skip("PUBLIC_880_TAPE points to the local pinned capture")
    return json.loads(Path(path).read_text())["instrs"]


def test_frozen_hash_compile_and_negative_mutations(public_tape):
    group = (3, 0)
    groups, modes = discover(public_tape, {group})
    index, owners, inputs, constants = bind(public_tape, groups, modes)
    specs = {group: spec("lazy", 1)}
    report, plan = _geometry(index, owners, inputs, constants, groups, specs, 1, 8)
    assert report["status"] == "OPTIMAL"
    _, proof = install(public_tape, index, owners, inputs, specs, plan)
    assert proof["proved_generated_words"] == 88

    scalar_fma = [(pc, "alu" if slot[0] == "multiply_add" else engine, slot, node, lane)
                  for pc, engine, slot, node, lane in plan]
    with pytest.raises(ValueError, match="multiply_add requires the vector engine"):
        install(public_tape, index, owners, inputs, specs, scalar_fma)

    pc, engine, slot, id, lane = plan[0]
    bad_constant = (pc, engine, (*slot[:-1], slot[-2]), id, lane)
    with pytest.raises(ValueError, match="generated constant drift"):
        install(public_tape, index, owners, inputs, specs, [bad_constant, *plan[1:]])

    with pytest.raises(ValueError, match="typed outside observation drift"):
        install(public_tape, index, owners, inputs, specs, plan[:-1])

    clobber = (pc, engine, (slot[0], slot[2], *slot[2:]), id, lane)
    with pytest.raises(ValueError, match="(?:outside reaching-version|generated dependency) drift|ambiguous write"):
        install(public_tape, index, owners, inputs, specs, [clobber, *plan[1:]])


def test_true_output_and_predicate_taps(public_tape):
    report, witness = study(public_tape, {(8, 0)}, 8, 2)
    assert witness is not None
    assert report["emitted"] == {"valu": 12}
    assert {item["tag"][1] for item in report["outside_taps"]} == {"repair", "bit"}
    assert report["replay"]["cycles"] == 880


def test_coupled_packet_output_is_an_internal_hash_version(public_tape):
    group = (3, 0)
    report, witness = study(public_tape, {group}, 8, 2, split_scalar=True,
                            unaligned=True, coupled={group})
    assert witness is not None
    assert report["emitted"] == {"alu": 8, "valu": 11}
    ports = report["solver_owned_prehash"]
    assert len(ports) == 8
    assert len({port["new_word"] - port["lane"] for port in ports}) == 1
    assert all(port["new_word"] != port["old_word"] for port in ports)
    assert all(port["tag"][1] != "prehash" for port in report["outside_taps"])
    assert report["proof"]["proved_generated_words"] == 96
    replayed, proof = verify_recorded_plan(public_tape, report)
    assert replayed == witness
    assert proof == report["proof"]
    report["plan"][0]["slot"] = (*report["plan"][0]["slot"][:-1], 0)
    with pytest.raises(ValueError, match="generated prehash port drift"):
        verify_recorded_plan(public_tape, report)


def test_generated_lazy_state_links_adjacent_packet_hashes(public_tape):
    selected = {(3, 0), (4, 0)}
    report, witness = study(public_tape, selected, 8, 2, split_scalar=True,
                            unaligned=True, coupled=selected)
    assert witness is not None
    assert len(report["solver_owned_prehash"]) == 16
    link, = report["generated_cross_band_inputs"]
    assert link["producer"] == (3, 0)
    assert link["consumer"] == (4, 0)
    assert link["role"] == "state"
    assert all(not lane["has_exterior_reader"] for lane in link["lanes"])
    assert len({lane["new_word"] - offset for offset, lane in enumerate(link["lanes"])}) == 1


def test_all_depth_census_distinguishes_live_tail_modes(public_tape):
    from scripts.research.frozen_hash_band import census

    report = census(public_tape)
    assert report["bands"] == 512
    assert report["tail_profiles"]["fused-child"] == 2
    assert report["tail_profiles"]["true-before-no-bit"] == 4
    by_group = {row["band"]: row for row in report["rows"]}
    assert by_group[10, 0]["live_taps"] == {"hash": 8}
    assert by_group[3, 2]["unpin_eligible_prehash_lanes"] == 7
    assert by_group[4, 20]["unpin_eligible_prehash_lanes"] == 6
