import json
import os
from pathlib import Path
from random import Random

import pytest

from scripts.research.frozen_hash_band import (
    MASK, _geometry, bind, discover, install, scalar_eval, spec, study,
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
    groups = discover(public_tape, {group})
    index, owners, inputs, constants = bind(public_tape, groups)
    specs = {group: spec("lazy", 1)}
    report, plan = _geometry(index, owners, inputs, constants, groups, specs, 1, 8)
    assert report["status"] == "OPTIMAL"
    _, proof = install(public_tape, index, owners, inputs, specs, plan)
    assert proof["proved_generated_words"] == 88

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
