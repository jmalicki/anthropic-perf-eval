"""Replay retaining the original raw data while computing certified late addresses."""

from collections import Counter
from hashlib import sha256
import json
import problem
from upstream.tests import frozen_problem
from scripts.research.scratch_version_layout import ScratchLayout, allocate, verify_versions
from replay_temporal import archive
from frame import prove
from compact import schedule
from replay import run, wire
from lifetime import delay, pressure
from restore_address import preserve_equal, shorten


def main():
    n, original = archive("logical.json.gz", "596db0bda422ece01f24a57fb5c2928cf9948ad5d4d64090ce145deb30531cf7")
    preserved, edits = preserve_equal(original, n)
    moved, byengine = delay(preserved)
    next_word, trial = shorten(moved, n, 14)
    layout = ScratchLayout(trial, next_word)
    physical = layout.lower(allocate(layout, 1536, repack_one=True))
    checked = verify_versions(trial, physical, next_word, 1536)
    compact = schedule(physical)
    digest = sha256(wire(compact)).hexdigest()
    if digest != "58f9a484cb18628ce2ab3c2ee2185e284feba87be59d5d2443efe057c8b9dfe2":
        raise ValueError(f"physical tape mismatch {digest}")
    print(
        json.dumps(
            {
                "input_peak": max(pressure(ScratchLayout(original, n), n, len(original))),
                "preservation_peak": max(pressure(ScratchLayout(preserved, n), n, len(preserved))),
                "motion_peak": max(pressure(ScratchLayout(moved, n), n, len(moved))),
                "logical_peak": max(pressure(layout, next_word, len(trial))),
                "narrowed_stores": edits,
                "delayed": byengine,
                "checked_read_lanes": checked,
                "issues": dict(Counter(e for b in compact for e, s in b.items() for _ in s)),
                "sha256": digest,
                "frames": [prove(compact, h) for h in (7, 8)],
                "machines": [run(m, compact, s) for m in (problem, frozen_problem) for s in (1, 67, 123, 9241)],
            },
            sort_keys=True,
        )
    )


if __name__ == "__main__":
    main()
