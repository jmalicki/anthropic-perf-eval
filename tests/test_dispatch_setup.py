"""Check that the charged dispatch fixtures really define their private operands."""

import pytest

from scripts.research import dispatch_replay as replay
from scripts.research import dispatch_rungs as rung
from scripts.research.dispatch_setup import charge_setup, store_address_constants


@pytest.mark.parametrize("layout", ("frozen7", "local8"))
@pytest.mark.parametrize("name", ("native-gather", "native-chain", "native-chain-promoted"))
def test_entry_operands_and_frame(layout, name):
    source = replay.fixture(name, 1, layout=layout, case_origin=None if name == "native-gather" else 128)
    paid = charge_setup(source)
    assert set(paid.constants) == {0, rung.P_WORD, rung.ONE, *range(rung.ONE_VEC, rung.ONE_VEC + 8)}
    addresses = store_address_constants(paid)
    if name == "native-chain":
        assert sorted(addresses.values()) == list(
            range(rung.LAYOUT_HEADERS[layout][5], rung.LAYOUT_HEADERS[layout][5] + 24, 3)
        )
    else:
        assert not addresses
    # The symbolic and concrete contracts read from the charged input map.
    replay.replay(paid, 1, layout=layout, source_program=paid, seeds=(0,))


def test_paid_consumer_proves_hash_and_observes_child_polarity():
    from dataclasses import replace
    from scripts.research import dispatch_consumer as consumer

    source = replay.fixture("native-chain-promoted", 1, layout="frozen7", case_origin=128)
    source = charge_setup(consumer.extend(source, 1, "frozen7"))
    verified = consumer.verify_all_paths(source, 1, layout="frozen7", source_program=source)
    assert verified.ok and verified.cycles_exact
    code = list(source.code)
    pc, slot = next(
        (pc, slot) for pc, bundle in enumerate(code) for slot in bundle.get("flow", ()) if slot[0] == "vselect"
    )
    op, dest, condition, yes, no = slot
    code[pc] = {**code[pc], "flow": [(op, dest, condition, no, yes)]}
    with pytest.raises(ValueError, match="replay changed expected"):
        consumer.replay(replace(source, code=code), 1, layout="frozen7", source_program=source)


@pytest.mark.parametrize("layout", ("frozen7", "local8"))
def test_child_only_chain_preserves_late_selected_child_and_frame(layout):
    from scripts.research import dispatch_consumer as consumer
    from scripts.research.dispatch_child_pairs import child_only

    source = replay.fixture("native-chain", 1, layout=layout, case_origin=128, record_fields=(2, 0, 1))
    native = charge_setup(consumer.extend(source, 1, layout))
    compact = charge_setup(consumer.extend(child_only(source, layout), 1, layout))
    old = consumer.verify_all_paths(native, 1, layout=layout)
    new = consumer.verify_all_paths(compact, 1, layout=layout)
    assert old.ok and new.ok
    (original_issues,), (compact_issues,) = old.path_issues, new.path_issues
    assert tuple(a - b for a, b in zip(original_issues, compact_issues, strict=True)) == (1, 0, 1, 0, 0)
    consumer.replay(compact, 1, layout=layout, seeds=(0,))


def test_child_only_chain_refuses_an_existing_postchain_observer():
    from scripts.research import dispatch_consumer as consumer
    from scripts.research.dispatch_child_pairs import child_only

    source = replay.fixture("native-chain", 1, layout="frozen7", case_origin=128)
    with pytest.raises(ValueError, match="outside the closed case chain"):
        child_only(consumer.extend(source, 1, "frozen7"), "frozen7")


@pytest.mark.parametrize("layout", ("frozen7", "local8"))
def test_child_only_refuses_direct_jump_to_undeclared_load(layout):
    from dataclasses import replace
    from scripts.research.dispatch_child_pairs import child_only

    source = replay.fixture("native-chain", 1, layout=layout, case_origin=128, record_fields=(2, 0, 1))
    code = list(source.code)
    for pc in source.stages[-2]:
        code[pc] = code[pc] | {"flow": [("jump", len(code))]}
    code.extend([{"load": [("load", 1499, 1500)]}, {"flow": [("halt",)]}])
    observed = replace(source, code=code, constants=source.constants | {1500: rung.LAYOUT_HEADERS[layout][5]})
    with pytest.raises(ValueError, match="outside the closed case chain"):
        child_only(observed, layout)


def test_child_only_refuses_jump_over_a_declared_store_stage():
    from dataclasses import replace
    from scripts.research.dispatch_child_pairs import child_only

    source = replay.fixture("native-chain", 1, layout="frozen7", case_origin=128)
    code = list(source.code)
    for pc in source.stages[-3]:
        code[pc] = code[pc] | {"flow": [("jump", source.stages[-1][0])]}
    with pytest.raises(ValueError, match="next declared stage"):
        child_only(replace(source, code=code), "frozen7")
