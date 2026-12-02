"""Recompile the archived address-form witness under the wrapped and graded contracts."""

from __future__ import annotations

import argparse
import gzip
import hashlib
import json
import subprocess
import sys
from pathlib import Path

from generate_ssa_kernel import save_kernel_to_json
from kernel_build_args import build_kernel_with_args
from scripts.address_forms_producer import implements, match_sites, materialise
from scripts.study_bank_pointer import simulator_check
from solver.emission_plan import expand_plan

ROOT = Path(__file__).resolve().parents[1]
PLAN = ROOT / "docs/studies/stage1-portable-address-902-plan.json"
ARCHIVE = ROOT / "docs/research/897-witness/kernel.json.gz"


def verify(out):
    out.mkdir(parents=True, exist_ok=True)
    plan = json.loads(PLAN.read_text())
    emission = expand_plan(plan, 16, 32, 10)
    report = {}
    programs = {}
    for contract, expected_cycles in (("per-yield-wrapped", 897), ("graded", 895)):
        options = dict(plan["build_options"], execution_contract=contract)
        baseline_path = out / f"{contract}.baseline.ssa.json"
        build_kernel_with_args(emission_plan=emission, output_json=str(baseline_path), verbose=False, **options)
        baseline = json.loads(baseline_path.read_text())
        sites = sorted(match_sites(baseline), key=lambda site: site["region"]["group"])
        # Supplied choices reproduce the historical witness. They are not a search rule.
        encoding = {str(site["address"]): form for site, form in zip(sites, "aa" + "b" * 30, strict=True)}
        options.update(materialise(encoding, baseline))
        scheduler_path = out / f"{contract}.ssa.json"
        instrs, stats = build_kernel_with_args(
            emission_plan=emission, output_json=str(scheduler_path), verbose=False, **options
        )
        kernel_path = out / f"{contract}.kernel.json"
        save_kernel_to_json(instrs, str(kernel_path), 10, 256, 16, 123)
        kernel_bytes = kernel_path.read_bytes()
        if contract == "per-yield-wrapped" and kernel_bytes != gzip.decompress(ARCHIVE.read_bytes()):
            raise AssertionError("wrapped build differs from the archived witness")
        measurement = simulator_check(instrs)
        cycles = measurement["cycles"]
        if cycles != expected_cycles or stats["peak_live"] != 1533:
            raise AssertionError(f"{contract}: got {cycles} cycles, peak scratch {stats['peak_live']}")
        checked = implements(scheduler_path, encoding, baseline)["checked"]
        subprocess.run(
            ["sh", "scripts/check_upstream.sh", "--strict", "--kernel", str(kernel_path)], cwd=ROOT, check=True
        )
        proof = subprocess.run(
            [
                sys.executable,
                "-m",
                "verification.kernel_dataflow",
                "--kernel",
                str(kernel_path),
                "--scheduler",
                str(scheduler_path),
            ],
            cwd=ROOT,
            capture_output=True,
            text=True,
            check=True,
        ).stdout
        if "PROVED" not in proof:
            raise AssertionError(proof)
        programs[contract] = instrs
        report[contract] = dict(
            cycles=cycles,
            score_kind=measurement["score_kind"],
            samples=measurement["samples"],
            peak_scratch=stats["peak_live"],
            checked_address_sites=len(checked),
            sha256=hashlib.sha256(kernel_bytes).hexdigest(),
            dataflow=proof.strip(),
        )
    if programs["graded"] != programs["per-yield-wrapped"][1:-1]:
        raise AssertionError("graded build differs from the archived body")
    return report


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--out", type=Path, required=True)
    report = verify(ap.parse_args().out.resolve())
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
