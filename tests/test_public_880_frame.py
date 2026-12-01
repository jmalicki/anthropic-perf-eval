"""Tests for the frozen7 frame and two concrete mutations of the 888 witness."""

import json
import os
from copy import deepcopy
from pathlib import Path

import pytest

from scripts.research.frozen_frame_envelope import analyze
from scripts.research.public_880_frame import (
    AccessMachine,
    FrameError,
    INITIAL_INDEX_READS,
    abstract_entry,
    benchmark_entry,
    construct,
    load_donor,
    materialize,
    prove_envelope,
    replay,
    verify,
)


def test_conditional_vector_store_and_precommit_load():
    tape = [
        {"load": [["const", 1, 1], ["const", 2, 16]]},
        {"load": [["load", 3, 2]]},
        {"alu": [["&", 4, 3, 1]]},
        {"load": [["vload", 32, 0]], "store": [["vstore", 4, 48]]},
        {"load": [["load", 5, 32]]},
    ]
    # The store may choose base 0 or 1. The coissued load sees old memory[0],
    # so its first lane still holds 16 and is a usable address next bundle.
    events = analyze(tape, [16] + [0] * 15 + [None])
    assert events[3].may_write == set(range(9))
    assert not events[3].must_write
    assert events[4].may_read == {16}


@pytest.fixture(scope="module")
def witness():
    default = Path("artifacts/public-kernels/880.kernel.json")
    explicit = os.environ.get("PUBLIC_880_TAPE")
    path = Path(explicit) if explicit else default
    if explicit is None and not path.is_file():
        pytest.skip("provide PUBLIC_880_TAPE or cache the verified public 880 archive")
    donor = load_donor(path)
    events, last_touch, _, _ = prove_envelope(donor)
    return donor, construct(donor, events, last_touch)


def test_strong_frame(witness):
    donor, schedule = witness
    verify(donor, schedule)
    assert len(donor) == 880
    assert replay(materialize(schedule), (123, 9241)) == [888] * 4


def test_archive_pin_rejects_altered_instruction(witness, tmp_path):
    donor, _ = witness
    changed = deepcopy(donor)
    changed[0]["load"][1][2] ^= 1
    capture = tmp_path / "wrong.kernel.json"
    capture.write_text(json.dumps({"instrs": changed}))
    with pytest.raises(ValueError, match="program SHA-256 mismatch"):
        load_donor(capture)


def test_address_envelope_with_every_entry_index_unconstrained(witness):
    donor, _ = witness
    entry = abstract_entry()
    for index in INITIAL_INDEX_READS:
        entry[index] = None
    events, _, _, _ = prove_envelope(donor)
    assert analyze(donor, entry) == events


def test_actual_scratch_clobber(witness):
    donor, schedule = witness
    modified = deepcopy(schedule)
    # The donor's bundle 0 defines a pointer at scratch 958. The coissued
    # ALU slot overwrites it one bundle before its original vector load.
    modified.added[1]["alu"].append(["+", 958, 0, 0])
    image = benchmark_entry(123)
    for candidate, load_word in ((schedule, 2318), (modified, 0)):
        tape = materialize(candidate)
        sim = AccessMachine(image, tape)
        core = sim.cores[0]
        for bundle in tape[:3]:
            sim.step(bundle, core)
        assert min(sim.accesses[2][0]) == load_word
    with pytest.raises(FrameError, match="scratch clobber at donor boundary 1"):
        verify(donor, modified)


def test_uncovered_restore(witness):
    donor, schedule = witness
    modified = deepcopy(schedule)
    removed = modified.suffix.pop()
    assert removed.keys() == {"store"}
    with pytest.raises(FrameError, match="uncovered restore words"):
        verify(donor, modified)
    with pytest.raises(ValueError, match="exit memory at word"):
        replay(materialize(modified), (123,))
