"""The test needs no third-party instruction tape."""

import multiprocessing

from scripts.research.public_861_child_slice import compare


def test_pinned_child_route_and_unpinned_frame_companion():
    with multiprocessing.get_context("spawn").Pool(1) as pool:
        report = pool.apply(compare)
    assert report["pinned_registration"] == "VERIFIED"
    assert report["symbolic_cases"] == 512
    assert report["strict_registration"] == "INVALID"
    assert "unrestored live memory" in report["strict_detail"]
    assert report["values_live_registration"] == "INVALID"
    assert "2486" in report["values_live_detail"]
    assert report["split_registration"] == "INVALID"
    assert "pinned owner epoch" in report["split_detail"]
    assert report["witnesses"]["pinned"]["realized"] == report["requested"]
    assert report["witnesses"]["pinned"]["work"]["store"] == 13
    assert report["witnesses"]["scratch"]["work"]["store"] == 1
    assert report["unpinned"]["status"] == "OPTIMAL"
    assert report["unpinned"]["objective"] == 7
    assert "scratch-route" in report["unpinned"]["covers"][0]
    later = report["unpinned_with_following_owner_observer"]
    assert later["objective"] == 8
    assert len(later["covers"]) == 2
