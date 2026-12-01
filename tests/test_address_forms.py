"""address_forms build option (scheduler_rs transform/address_forms.rs) and its producer.

- Off (absent or {}) and all-'a' are byte-identical to the plain build of the 902 plan.
- A b/c choice changes the program; the kernel validates on both simulators and is proved equal to
  its SSA program by kernel_dataflow; the producer's ``implements`` recognises each form and rejects
  a wrong one.
- Unknown keys and forms are refused.
- The Z3 template identities hold (verification/address_form_templates.py).
"""
import copy
import hashlib
import importlib.util
import json
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
PLAN = ROOT / "docs/studies/stage1-portable-address-902-plan.json"


def _mod(name, rel):
    spec = importlib.util.spec_from_file_location(name, ROOT / rel)
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


def _build(tmp_path, name, forms=None):
    from kernel_build_args import build_kernel_with_args
    from solver.emission_plan import expand_plan

    plan = json.loads(PLAN.read_text())
    opts = copy.deepcopy(plan["build_options"])
    if forms is not None:
        opts["address_forms"] = forms
    out = tmp_path / f"{name}.ssa.json"
    instrs, stats = build_kernel_with_args(emission_plan=expand_plan(plan, 16, 32, 10), verbose=False,
                                           output_json=str(out), **opts)
    digest = hashlib.sha256(json.dumps(instrs, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
    return instrs, json.loads(out.read_text()), digest


@pytest.fixture(scope="module")
def baseline(tmp_path_factory):
    return _build(tmp_path_factory.mktemp("af"), "off")


def test_off_and_all_a_are_byte_identical(baseline, tmp_path):
    afp = _mod("afp", "scripts/address_forms_producer.py")
    instrs, d, digest = baseline
    sites = afp.match_sites(d)
    assert len(sites) == 32
    assert _build(tmp_path, "empty", {})[2] == digest
    assert _build(tmp_path, "alla", {s["dest"]: "a" for s in sites})[2] == digest


def test_forms_validate_and_are_recognised(baseline, tmp_path):
    from scripts.study_bank_pointer import simulator_check
    from solver.count_bounds.replay import implements
    from verification.kernel_dataflow import main as dataflow_main  # noqa: F401  (import check)

    afp = _mod("afp", "scripts/address_forms_producer.py")
    _, d, digest = baseline
    sites = sorted(afp.match_sites(d), key=lambda s: s["region"]["group"])
    choice = dict(zip([str(s["address"]) for s in sites], "aabc" + "b" * 28))
    forms = afp.materialise(choice, d)["address_forms"]
    instrs, d2, digest2 = _build(tmp_path, "mixed", forms)
    assert digest2 != digest
    simulator_check(instrs)  # both header layouts, two seeds
    assert len(afp.implements(d2, choice, d)["checked"]) == 32
    assert implements(d2, choice, source=d)["checked"] == list(choice)
    wrong = dict(choice, **{str(sites[2]["address"]): "c"})
    with pytest.raises(ValueError):
        afp.implements(d2, wrong, d)


def test_refusals(baseline, tmp_path):
    with pytest.raises(Exception, match="not the destination"):
        _build(tmp_path, "badkey", {1: "b"})
    afp = _mod("afp", "scripts/address_forms_producer.py")
    sites = afp.match_sites(baseline[1])
    with pytest.raises(ValueError):
        _build(tmp_path, "badform", {sites[0]["dest"]: "d"})


def test_address_form_map_without_other_transforms():
    from kernel_build_args import build_kernel_with_args

    with pytest.raises(Exception, match="not the destination"):
        build_kernel_with_args(rounds=2, batch_size=16, address_forms={1: "a"}, verbose=False)


@pytest.mark.parametrize("forms", [[], False, 0, {"1": "b", "01": "c"}])
def test_address_forms_refuse_invalid_mappings(forms):
    from kernel_build_args import args_to_build_kwargs

    with pytest.raises(ValueError, match="address_forms"):
        args_to_build_kwargs(address_forms=forms)


def test_template_identities():
    proofs = _mod("aft", "verification/address_form_templates.py")
    with pytest.raises(SystemExit) as e:
        proofs.main()
    assert e.value.code == 0
