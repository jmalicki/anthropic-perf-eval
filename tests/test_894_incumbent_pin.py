"""Pin the 894-cycle incumbent (graded contract: no pause bundles; valid on the upstream tests) (docs/studies/stage1-graded-address-894-plan.json).

The 895 plan with `cached_pair_high="broadcast"` (#257) and `header-read` (#252) appended to
its transform list, built at the plan's own greedy settings with the 895 witness's address
forms (`aa` then 30 x `b`). Greedy builds are deterministic, so a different cycle count or
kernel hash means the compiler changed. 16-round build: CI only.
"""

import json
import subprocess
import sys
import tempfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

PLAN = ROOT / "docs/studies/stage1-graded-address-894-plan.json"


@pytest.mark.ci_only
def test_894_plan_replays_to_894_proved_and_passed():
    import hashlib

    from scripts.research.greedy_neighbourhood import build_one

    plan = json.loads(PLAN.read_text())
    with tempfile.TemporaryDirectory() as out:
        row = build_one(plan, dict(plan["build_options"]), 16, Path(out), "pin", plan["incumbent"]["address_encoding"])
        assert row.get("proved"), row.get("error")
        assert row.get("passed"), row.get("error")
        assert row["cycles"] == plan["incumbent"]["cycles"] == 894
        digest = hashlib.sha256(Path(row["kernel"]).read_bytes()).hexdigest()
        assert digest == plan["incumbent"]["kernel_sha256"]
        # The unmodified upstream harness (frozen 7-word header) on the saved kernel.
        strict = subprocess.run(
            ["sh", "scripts/check_upstream.sh", "--strict", "--kernel", row["kernel"]],
            cwd=ROOT,
            capture_output=True,
            text=True,
        )
        assert strict.returncode == 0, strict.stdout[-2000:] + strict.stderr[-2000:]
        cycles = {line.split()[-1] for line in strict.stdout.splitlines() if line.startswith("CYCLES:")}
        assert cycles == {"894"}, cycles
