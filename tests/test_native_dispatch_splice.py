"""Optional exact-fixture whole-image replay of the native dispatch probe."""

import os
import pytest


def test_fixed_image_splice_dual_layout():
    fixture = os.environ.get("NATIVE_DISPATCH_FIXTURE_DIR")
    if not fixture:
        pytest.skip("set NATIVE_DISPATCH_FIXTURE_DIR to the exact archived 895 fixture")
    from scripts.research.native_dispatch_splice import splice
    from scripts.study_bank_pointer import simulator_check

    image, metadata = splice(fixture)
    assert metadata["cut"] == 831 and metadata["capture"] == 787
    assert metadata["extra_dynamic_cycles"] == 24
    assert simulator_check(image)["cycles"] == 919
