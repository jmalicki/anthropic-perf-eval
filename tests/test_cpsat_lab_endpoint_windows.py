import copy
import json

import pytest

from packages.cpsat_lab.cpsat_lab import diagnose_endpoint_windows, replay_endpoint_certificate
from packages.cpsat_lab.cpsat_lab.cli import main


def warehouse(horizon):
    loads = ("crate red", "crate blue", "crate green")
    return {
        "schema_version": 1,
        "horizon": horizon,
        "jobs": [
            *({"name": name, "resource": "crane"} for name in loads),
            {"name": "release shipment", "resource": "desk"},
        ],
        "resources": {"crane": 1, "desk": 1},
        "edges": [[name, "release shipment", 1] for name in loads],
    }


def test_cli_replays_named_resource_conflict(tmp_path, monkeypatch, capsys):
    dag = tmp_path / "warehouse.json"
    dag.write_text(json.dumps(warehouse(3)))
    monkeypatch.setattr("sys.argv", ["cpsat-lab", "endpoints", str(dag)])
    main()
    diagnosed = json.loads(capsys.readouterr().out)
    assert diagnosed["status"] == "infeasible"
    assert diagnosed["work"]["probes"] >= 1
    assert diagnosed["last_witness"]["resource"] == "crane"
    assert set(diagnosed["last_witness"]["jobs"]) == {"crate red", "crate blue", "crate green"}
    proof = tmp_path / "proof.json"
    proof.write_text(json.dumps(diagnosed))
    monkeypatch.setattr("sys.argv", ["cpsat-lab", "endpoints", str(dag), "--verify", str(proof)])
    main()
    replay = json.loads(capsys.readouterr().out)
    assert replay["last_witness"] == diagnosed["last_witness"]
    assert replay["empty_job"] == diagnosed["empty_job"]


def test_feasible_control_digest_tampering_and_shape_validation():
    spec = warehouse(4)
    result = diagnose_endpoint_windows(spec)
    assert result["status"] == "inconclusive"
    for tick, job in enumerate(spec["jobs"]):
        lo, hi = result["windows"][job["name"]]
        assert lo <= tick <= hi
    inner = diagnose_endpoint_windows(warehouse(3))
    with pytest.raises(ValueError, match="different scheduling DAG"):
        replay_endpoint_certificate(spec, inner["certificate"])
    damaged = copy.deepcopy(inner["certificate"])
    damaged["cuts"][0] = (*damaged["cuts"][0][:4], 0, 2)
    with pytest.raises(ValueError, match="fits engine capacity"):
        replay_endpoint_certificate(warehouse(3), damaged)
    spec["jobs"][0]["mandatory"] = False
    with pytest.raises(ValueError, match="mandatory unit"):
        diagnose_endpoint_windows(spec)


def test_budget_returns_only_replayed_domains_and_backward_edges_are_rejected():
    original = warehouse(3)
    bounded = diagnose_endpoint_windows(original, max_probes=0)
    assert bounded["status"] == "inconclusive"
    assert bounded["work"]["stopped"] == "probe_budget"
    assert bounded["certificate"]["cuts"] == []
    assert replay_endpoint_certificate(original, bounded["certificate"])["windows"] == bounded["windows"]
    cyclic = original | {"edges": [*original["edges"], ["release shipment", "crate red", 0]]}
    with pytest.raises(ValueError, match="forward edges"):
        diagnose_endpoint_windows(cyclic)
    for name, invalid in (("max_probes", 0.5), ("max_probe_jobs", True), ("max_relaxations", -1)):
        with pytest.raises(ValueError, match="nonnegative integer"):
            diagnose_endpoint_windows(original, **{name: invalid})
