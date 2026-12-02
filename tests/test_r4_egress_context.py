import pytest

from scripts.research.r4_egress_context import check_selected_egress, extra_mask_retirement
from scripts.research.ssa_slot_cut import work


def test_r4_retirement_depends_on_selected_readers_and_paid_donor_inputs():
    retirement = {"old bit"}
    readers = {"old address"}
    native = {"native full lazy hash"}
    donor = {"signed offset", "selected D5 address"}
    check_selected_egress(retirement, readers, native, donor, readers, donor)

    with pytest.raises(ValueError, match="retains a native R4 parity reader"):
        check_selected_egress(retirement, readers, native, donor, set(), donor)
    with pytest.raises(ValueError, match="omits a donor R4 offset"):
        check_selected_egress(retirement, readers, native, donor, readers, {"signed offset"})
    with pytest.raises(ValueError, match="already retired"):
        check_selected_egress(retirement, readers, native, donor, readers | retirement, donor)
    with pytest.raises(ValueError, match="removes a required full native R4 hash word"):
        check_selected_egress(retirement, readers, native, donor, readers | native, donor)


def test_mask_broadcast_retirement_accounts_for_all_readers_and_the_scalar_source():
    broadcast = (8, "valu", 0)
    source = (7, "flow", 0)
    old_bit = (23, "alu", 0)
    other_reader = (30, "valu", 0)
    witness = {
        "retired_issue": broadcast,
        "reserved_scalar_source": source,
        "all_readers": [old_bit, other_reader],
        "work": work({broadcast}),
    }

    assert extra_mask_retirement(witness, {old_bit, other_reader}, {source}) == {broadcast}
    assert not extra_mask_retirement(witness, {old_bit}, {source})
    assert not extra_mask_retirement(witness, {old_bit, other_reader, broadcast}, {source})
    assert not extra_mask_retirement(witness, {old_bit, other_reader, source}, {source})
    assert not extra_mask_retirement(witness, {old_bit, other_reader}, set())
