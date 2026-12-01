import pytest

from scripts.research.r4_egress_context import check_selected_egress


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
