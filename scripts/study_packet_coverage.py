"""Regenerate shape-matched calibration for Stage 1 bank/pointer refinement."""

import argparse
import json
import tempfile
from dataclasses import asdict
from pathlib import Path

from scripts.emission_bank_pointer_choices import CALIBRATION, PROFILE_OPTIONS
from scripts.study_bank_pointer import Trial, measure, trial_options


def trials(root_groups):
    if root_groups == 31:
        yield Trial(0, unsigned_cse=True)
        for start, quota in ((8, 16), (8, 32), (9, 16)):
            yield Trial(0, pointer_mode="window-flow", pointer_limit=quota, pointer_start=start, unsigned_cse=True)
        return
    for width in (4, 8, 16, 32):
        yield Trial(width)
        for bank in sorted({1, width // 2, width}):
            yield Trial(width, bank_limit=bank)
        for mode, start, quota in (
            ("scalar", 8, 32),
            ("window", 8, 32),
            ("window-flow", 8, 32),
            ("window-flow", 9, 16),
        ):
            yield Trial(width, pointer_mode=mode, pointer_limit=quota, pointer_start=start)


def calibrate(out):
    seed = json.loads(CALIBRATION.with_name("stage1-packet-935-plan.json").read_text())
    options = seed["build_options"]
    profiles = []
    with tempfile.TemporaryDirectory() as temp:
        for root_groups, shallow_groups, affine_limit in (
            *((31, groups, 28) for groups in (0, 2, 4, 8, 12, 16, 24, 32)),
            (32, 32, 28),
            (32, 32, 32),
        ):
            prefix = list(options["pack_xor_prefix"])
            prefix[4] = shallow_groups
            profile = dict(zip(PROFILE_OPTIONS, (root_groups, [shallow_groups, 32], prefix, affine_limit)))
            rows = []
            for trial in trials(root_groups):
                chosen = trial_options(options | profile, trial)
                plan = seed | {"build_options": chosen}
                row = asdict(trial) | measure(Path(temp), plan)
                rows.append(row)
                print(
                    root_groups, shallow_groups, affine_limit, trial, row.get("cycles", row.get("refused")), flush=True
                )
            profiles.append({"options": profile, "trials": rows})
    out.write_text(json.dumps(profiles, indent=2) + "\n")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("out", type=Path)
    calibrate(parser.parse_args().out)
