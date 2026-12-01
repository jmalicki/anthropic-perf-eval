"""Reprove the model law offline and instantiate it with all proof engines unavailable."""

from __future__ import annotations

import hashlib
import json
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory

import pytest

ROOT = Path(__file__).resolve().parents[1]


def reduction():
    return {
        "name": "two-stage vector reduction",
        "resources": {"alu": 8, "valu": 1, "flow": 1, "load": 1, "store": 1},
        "horizon": 3,
        "background": {"usage": {"valu": {"0": 1, "1": 1, "2": 1}}},
        "inputs": {"x": {}, "weights": {}, "acc": {}},
        "sites": [
            {
                "id": "term",
                "alts": {
                    "expanded": {
                        "ops": [
                            {"id": "mul", "engine": "valu", "shiftable": True, "preds": ["x", "weights"]},
                            {"id": "sum", "engine": "valu", "shiftable": True, "preds": ["mul", "acc"]},
                        ],
                        "out": "sum",
                    },
                    "fused": {
                        "ops": [{"id": "fma", "engine": "valu", "release": 1, "preds": ["x", "weights", "acc"]}],
                        "out": "fma",
                    },
                },
                "readers": [{"id": "write", "engine": "store"}],
            }
        ],
    }


def exercise_without_solvers():
    """Fresh interpreter: all kernel-specific work below is solver free."""

    class BlockSolvers:
        def find_spec(self, fullname, path=None, target=None):
            if fullname.partition(".")[0] in {"ortools", "z3"}:
                raise AssertionError(f"unexpected optimizer/prover import {fullname}")

    sys.meta_path.insert(0, BlockSolvers())
    sys.path.insert(0, str(ROOT))
    from solver.count_bounds import offline, stage1
    from solver.count_bounds.__main__ import main, reduced
    from solver.count_bounds.instance import INSTANCE_DIR, load
    from solver.count_bounds.upper import first_fit
    from solver.count_bounds.validate import validate

    small = reduction()
    witness = {
        "encoding": {"term": "expanded"},
        "ops": {
            "term.expanded.mul": {"cycle": 0, "shifted": True},
            "term.expanded.sum": {"cycle": 1, "shifted": True},
            "term.r.write": {"cycle": 2, "shifted": False},
        },
    }
    witness["addrs"] = first_fit(small, witness)
    startup = load(INSTANCE_DIR / "startup_const_2r16_w0_3.json")
    data = json.loads((ROOT / "tests/fixtures/interval_energy_startup_witness.json").read_text())
    assert data["instance_sha256"] == startup["_sha256"]
    placed = {op: {"cycle": cycle, "shifted": False} for op, cycle in data["cycles"].items()}
    trace = {"encoding": data["encoding"], "ops": placed, "addrs": data["addrs"]}

    for inst, schedule, optimum, excluded in (
        (small, witness, 3, {"term": ["fused"]}),
        (startup, trace, 4, {"2": ["alu:add:2:2", "alu:shl:2:1"]}),
    ):
        assert validate(inst, schedule)["ok"]
        assert stage1.analyse(inst)["energy_rule"] == "count-bounds/interval-energy@1"
        certificate = offline.derive(inst, schedule)
        checked = offline.assess(inst, schedule, json.loads(json.dumps(certificate)))
        changed = dict(certificate, energy_rule="mismatched")
        with pytest.raises(ValueError, match="rule reference"):
            offline.assess(inst, schedule, changed)
        legacy = dict(certificate, schema=offline.LEGACY_SCHEMA)
        del legacy["energy_rule"]
        assert offline.assess(inst, schedule, legacy) == checked
        assert checked["lower_bound"] == checked["upper"] == optimum
        assert checked["restrictions"] == {"fix_not": excluded}
        folded, _, _ = reduced(inst, {"U": optimum, "restrictions": checked["restrictions"]})
        assert validate(folded, schedule)["ok"]
        if inst is small:
            # A scalarized multiply and add remain legal despite zero free VALU slots.
            proof = certificate["excludes"][0][2]
            assert ["energy", "valu_fixed"] == json.loads(proof["terms"][0][0])[:2]
        else:
            assert ["energy", "arith", 2, 1] == json.loads(certificate["lower_proof"][1]["terms"][0][0])
        print(f"{inst['name']}: lower={optimum}, validated upper={optimum}, excluded={excluded}")

    # Exercise the public bounds command, including its normal greedy witness.
    with TemporaryDirectory() as tmp:
        path = Path(tmp) / "reduction.json"
        certificate = Path(tmp) / "proof.json"
        path.write_text(json.dumps(small))
        assert main(["bounds", str(path), "--offline", "--out", str(certificate)]) == 0
        assert main(["bounds", str(path), "--proof-in", str(certificate)]) == 0


def test_proof_instantiation_without_solvers():
    result = subprocess.run(
        [sys.executable, str(Path(__file__).resolve())], cwd=ROOT, text=True, capture_output=True, check=True
    )
    print(result.stdout)


def test_reprove_registered_counterexamples():
    pytest.importorskip("z3")
    from solver.count_bounds import energy_projection as energy
    from verification.count_energy import prove

    assert hashlib.sha256(energy.MANIFEST.read_bytes()).hexdigest() == energy.MANIFEST_SHA256
    assert prove() == json.loads(energy.MANIFEST.read_bytes())


def test_refuse_mismatched_target_arithmetic_lease_and_manifest(monkeypatch, tmp_path):
    from solver.count_bounds import energy_projection as energy
    from solver.count_bounds import stage1

    with pytest.raises(ValueError, match="width"):
        energy.bind_machine(reduction(), lanes=16)
    inst = reduction()
    inst["resources"]["alu"] = energy.MAX_BOUND
    with pytest.raises(ValueError, match="signed model domain"):
        stage1.analyse(inst)
    inst = reduction()
    inst.update(scope="PINNED", pinned_windows={"bank": {"layout_proof": "?", "read_before": 0, "cover_after": 2}})
    with pytest.raises(ValueError, match="layout proof"):
        stage1.analyse(inst)
    replacement = tmp_path / "unverified.json"
    replacement.write_text("{}")
    monkeypatch.setattr(energy, "MANIFEST", replacement)
    energy._registered_lanes.cache_clear()
    with pytest.raises(ValueError, match="manifest digest"):
        energy.bind_machine(reduction())


if __name__ == "__main__":
    exercise_without_solvers()
