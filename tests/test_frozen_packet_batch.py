import json
import os
from pathlib import Path

import pytest

from scripts.public_kernel_archive import canonical, sha256, verify_program
from scripts.research.demanded_packet_select import SelectView
from scripts.research.frozen_packet_batch import Offer, _joint_layout, study
from scripts.research.frozen_packet_splice import _full_replay
from scripts.research.frozen_region import FrozenRegion
from scripts.research.public_880_frame import load_donor


@pytest.mark.deep
def test_joint_layout_keeps_donor_when_a_required_companion_is_missing():
    tape = [{"load": [("const", 20, 1)]}]
    ref = (0, "load", 0)
    index = FrozenRegion(tape, (), start=0, stop=1)
    region = index.with_selection([ref], start=0, stop=1)
    offer = Offer((0, 0), region, [], {"view": SelectView(40, 30, (0,))},
                  [(0, "load", tape[0]["load"][0])], (10,), ((1, 0),))
    result, accepted, failures = _joint_layout(index, [offer], 5)
    assert result["status"] == "OPTIMAL" and not accepted
    assert failures[(0, 0)] == {"status": "UNAVAILABLE_COMPANION", "group_parities": [(1, 0)]}


@pytest.mark.deep
def test_public_880_d3_batch_splice():
    path = Path(os.environ.get("PUBLIC_880_TAPE", "artifacts/public-kernels/880.kernel.json"))
    if not path.exists():
        pytest.skip("set PUBLIC_880_TAPE to the verified local donor capture")
    data = json.loads(path.read_text())
    spec = json.loads(Path("scripts/research/reduced_880_even.json").read_text())
    tape = verify_program(data, {"program_sha256": spec["program_sha256"]})
    result, splice = study(tape, discovery_cases=4, cases=2)
    assert result["structural_streams"] == 112
    assert result["inferred_d3_streams"] == 64
    assert result["missing_d3_streams"] == []
    assert result["outcomes"] == {"ACCEPTED": 62, "ADDITIONAL_EXTERIOR_OUTPUT": 2}
    assert result["accepted_with_companion"] == 6
    assert result["groups_with_both_parities"] == 30
    assert result["groups_with_one_parity"] == 2
    assert result["joint"]["simultaneous_offers"] == 62
    assert result["joint"]["peak_simultaneous_anchor_windows"] == 7
    assert result["joint"]["peak_reserved_packet_scratch_words"] == 98

    expected = {(30, 0): (784, 629), (31, 0): (770, 670)}
    remaining = {}
    companions = {}
    for record in result["streams"]:
        key = record["group"], record["parity"]
        if record["result"]["status"] != "ACCEPTED":
            failed = record["result"]
            reader = failed["first_unpreserved_reader"]
            assert reader["vselect_operands"] == [{"operand": "true", "lane": 7, "result_read": False}]
            remaining[key] = failed["ports"][0]["word"], reader["slot"][0]
        if "requires" in record:
            companions[key] = record["requires"]
    assert remaining == expected
    assert companions[(15, 1)] == ((16, 1),)
    assert companions[(16, 1)] == ((15, 1),)
    assert result["physical_proof"]["outside_reads"] > 140000
    assert result["full_replay"]["cases"] == 2 and result["full_replay"]["cycles"] == 880
    assert len(splice) == len(tape) and result["witness_sha256"] == sha256(canonical(splice))
    for original, replacement in zip(tape, splice, strict=True):
        assert {engine: len(slots) for engine, slots in original.items()} == {
            engine: len(slots) for engine, slots in replacement.items()
        }
    counts = result["operation_provenance"]
    assert counts["compiler_emitted_operations"] == 558
    assert counts["donor_memory_read_issues"] == counts["changed_packet_destinations"] == 248
    assert counts["compiler_scheduled_root_or_select"] == 310


def test_full_replay_counts_an_emptied_bundle_on_the_frozen_machine():
    path = Path(os.environ.get("PUBLIC_880_TAPE", "artifacts/public-kernels/880.kernel.json"))
    if not path.exists():
        pytest.skip("set PUBLIC_880_TAPE to the verified local donor capture")
    donor = load_donor(path)
    original = [*donor, {"load": [("const", 0, 0)]}]
    candidate = [*donor, {}]
    assert _full_replay(original, candidate, 1)["cycles"] == 880
