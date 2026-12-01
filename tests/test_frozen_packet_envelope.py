import json
import os
from pathlib import Path

import pytest

from scripts.public_kernel_archive import canonical, sha256, verify_program
from scripts.research.frozen_packet_envelope import study
from scripts.research.frozen_packet_strong_frame import audit_packet
from scripts.research.packet_load_windows import Footprints
from verification.memory_alias import MemLayout


@pytest.mark.parametrize("field,value", [("rounds", 15), ("batch_size", 128), ("forest_height", 9)])
def test_frozen_capture_rejects_mismatched_layout_before_alias_analysis(field, value):
    metadata = {"forest_height": 10, "batch_size": 256, "rounds": 16, field: value}
    with pytest.raises(ValueError, match="frozen 880 capture requires"):
        study([], MemLayout.from_metadata(metadata))
    with pytest.raises(ValueError, match="frozen 880 capture requires"):
        audit_packet([], metadata, [], {})


def test_packet_fences_cover_all_eight_words_and_same_bundle_commit():
    tape = [
        {"load": [["const", 1, 40], ["const", 2, 47]]},
        {"load": [["const", 3, 60], ["const", 4, 100]]},
        {"store": [["store", 2, 4]]},
        {"store": [["store", 3, 4]]},
        {"store": [["store", 2, 4]], "load": [["vload", 20, 1]]},
        {},
    ]
    address = Footprints(tape, MemLayout())
    load = (4, "load", 0)
    assert address.loads[load].words == frozenset(range(40, 48))
    before, after = address.fences(load)
    assert before.slot == (2, "store", 0)
    assert after.slot == (4, "store", 0)
    assert not address.permits(load, 2)
    assert address.permits(load, 3) and address.permits(load, 4)
    assert not address.permits(load, 5)
    assert tuple(store.slot for store in address.crossed(load, 3)) == ((3, "store", 0),)


def test_unknown_store_blocks_retiming():
    tape = [
        {"load": [["const", 1, 40], ["const", 2, 7]]},
        {"load": [["load", 3, 2]]},
        {"store": [["store", 3, 1]]},
        {"load": [["vload", 20, 1]]},
    ]
    address = Footprints(tape, MemLayout())
    load = (3, "load", 0)
    assert address.stores[0].words is None
    assert not address.permits(load, 2)
    assert address.permits(load, 3)


@pytest.mark.deep
def test_no_hint_reconstructs_overlapping_public_packet_windows():
    path = Path(os.environ.get("PUBLIC_880_TAPE", "artifacts/public-kernels/880.kernel.json"))
    if not path.exists():
        pytest.skip("set PUBLIC_880_TAPE to the verified local donor capture")
    data = json.loads(path.read_text())
    spec = json.loads(Path("scripts/research/reduced_880_even.json").read_text())
    tape = verify_program(data, {"program_sha256": spec["program_sha256"]})
    keys = {(group, parity) for group in range(4) for parity in range(2)}
    report, witness = study(tape, MemLayout.from_metadata(data), keys=keys, discovery_cases=4, cases=2)
    assert report["admissible_streams"] == 8
    assert report["address_analysis"]["unknown_loads"] == report["address_analysis"]["unknown_stores"] == 0
    unhinted, hinted = (report["modes"][mode] for mode in ("no_hint", "hinted"))
    assert unhinted["timing_hint_count"] == 0
    assert hinted["timing_hint_count"] == 72
    for result in (unhinted, hinted):
        assert result["status"] in ("OPTIMAL", "FEASIBLE")
        assert result["full_replay"]["cycles"] == 880
        assert result["full_replay"]["cases"] == 2
    assert unhinted["physical_proof"]["moved_loads"] >= 1
    assert unhinted["crossed_disjoint_store_slots"] >= 1
    assert unhinted["witness_sha256"] == sha256(canonical(witness))
