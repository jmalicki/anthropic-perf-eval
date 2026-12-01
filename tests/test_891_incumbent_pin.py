"""Pin the 891-cycle incumbent (graded contract) of docs/studies/stage1-graded-891-plan.json.

The 902 plan with cached_pair_high broadcast, child-first packets carrying W8's
least-contended-8 R15 and r4-8 overlap sites, vector-constants (nine constants), and hash-tail-fold, header-read and
pointer-increments appended last, at the plan's own greedy settings. Greedy builds are
deterministic: a different cycle count or instruction hash means the compiler changed.
The saved kernel is also replayed on the unmodified upstream harness. 16 rounds: CI only.
"""

import hashlib
import json
import subprocess
import sys
import tempfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

PLAN = ROOT / "docs/studies/stage1-graded-891-plan.json"


@pytest.mark.ci_only
def test_891_plan_replays_to_891_proved_passed_and_strict():
    from scripts.research.greedy_neighbourhood import build_one

    plan = json.loads(PLAN.read_text())
    want = plan["incumbent"]
    with tempfile.TemporaryDirectory() as out:
        row = build_one(plan, dict(plan["build_options"]), 16, Path(out), "pin", want["address_encoding"])
        assert row.get("proved"), row.get("error")
        assert row.get("passed"), row.get("error")
        assert row["cycles"] == want["cycles"] == 891
        listing = json.dumps(row["instrs"], separators=(",", ":"), ensure_ascii=True).encode()
        assert hashlib.sha256(listing).hexdigest() == want["instr_sha256"]
        strict = subprocess.run(
            ["sh", "scripts/check_upstream.sh", "--strict", "--kernel", row["kernel"]],
            cwd=ROOT,
            capture_output=True,
            text=True,
        )
        assert strict.returncode == 0, strict.stdout[-2000:] + strict.stderr[-2000:]
        cycles = {line.split()[-1] for line in strict.stdout.splitlines() if line.startswith("CYCLES:")}
        assert cycles == {"891"}, cycles
        # check_upstream.sh also runs memory_contract_report (informational there); the pin
        # holds the recorded claim to it.
        frame = [line for line in strict.stdout.splitlines() if line.startswith("memory contract frame-preserving")]
        assert frame and frame[0].endswith(": holds"), frame or strict.stdout[-2000:]
