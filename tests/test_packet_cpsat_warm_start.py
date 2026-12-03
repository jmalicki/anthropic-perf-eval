"""The R16 warm-start caller reaches scheduling after resolving its address forms."""

import argparse
from pathlib import Path

import pytest

import kernel_build_args
from scripts import address_forms_producer
from scripts.research.packet_cpsat_warm_start import run
from scripts.research.packet_enqueue_control import fixtures


def test_resolved_address_materialization_is_removed_once(tmp_path, monkeypatch):
    class SchedulingReached(Exception):
        pass

    _, _, _, _, encoding = next(row for row in fixtures(8) if row[0] == "r16-reserve")
    forms = {"address_forms": {"r3.g0": "b"}}
    sites = [{"address": group, "region": {"group": group}} for group in range(len(encoding))]
    monkeypatch.setattr(address_forms_producer, "match_sites", lambda _: sites)
    monkeypatch.setattr(address_forms_producer, "materialise", lambda *_: forms)
    monkeypatch.setenv("SCHEDULER_EXPORT_ON_ERROR_PATH", str(tmp_path / "original-error-path"))

    def build(*, output_json, **kwargs):
        path = Path(output_json)
        if path.name == "address-materialization.json":
            path.write_text("{}")
            return [], {}
        assert kwargs["address_forms"] == forms["address_forms"]
        assert not path.with_name("address-materialization.json").exists()
        raise SchedulingReached

    monkeypatch.setattr(kernel_build_args, "build_kernel_with_args", build)
    args = argparse.Namespace(fixture="r16-reserve", policy="wavefront", out=tmp_path, greedy=True)
    with pytest.raises(SchedulingReached):
        run(args)
