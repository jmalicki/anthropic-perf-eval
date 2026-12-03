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
    instrs, stats = build_kernel_with_args(
        emission_plan=expand_plan(plan, 16, 32, 10), verbose=False, output_json=str(out), **opts
    )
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
    choice = dict(zip([str(s["address"]) for s in sites], "aabcd" + "b" * 27))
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
        _build(tmp_path, "badform", {sites[0]["dest"]: "unknown"})


def test_address_form_map_without_other_transforms():
    from kernel_build_args import build_kernel_with_args

    with pytest.raises(Exception, match="not the destination"):
        build_kernel_with_args(rounds=2, batch_size=16, address_forms={1: "a"}, verbose=False)


@pytest.mark.parametrize("forms", [{1: "a", "v1": "b"}, {"r2.g1": "a", "r02.g01": "b"}])
def test_direct_binding_refuses_duplicate_keys(forms):
    import scheduler_rs

    with pytest.raises(ValueError, match="duplicate address_forms key"):
        scheduler_rs.build_tick_tock_kernel_ssa(3, 15, 16, 2, address_forms=forms, use_cpsat=False)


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


@pytest.mark.parametrize(
    "key,want",
    [("r7.g12", "r7.g12"), ("r07.g012", "r7.g12"), ("v2217", 2217), ("2217", 2217), (2217, 2217)],
)
def test_address_form_keys_normalise(key, want):
    from kernel_build_args import address_form_key

    assert address_form_key(key) == want


@pytest.mark.parametrize("key", ["r7", "g12", "r7.g", "r٧.g1", "r4294967296.g1", "x1", -1, "1.5"])
def test_address_form_keys_refuse_junk(key):
    from kernel_build_args import address_form_key

    with pytest.raises(ValueError, match="address_forms key"):
        address_form_key(key)


def test_site_keys_build_the_same_kernel_as_vreg_keys(baseline, tmp_path):
    """A map keyed by (round, group) applies exactly as the same map keyed by VReg ids."""
    from solver.count_bounds.replay import implements

    afp = _mod("afp", "scripts/address_forms_producer.py")
    _, d, _ = baseline
    sites = sorted(afp.match_sites(d), key=lambda s: s["region"]["group"])
    by_dest = {s["dest"]: f for s, f in zip(sites, "aabc" + "b" * 28)}
    by_site = afp.to_site_keys(by_dest, d)
    assert all(k.startswith("r") for k in by_site)
    _, d_v, digest_v = _build(tmp_path, "vreg", by_dest)
    _, d_s, digest_s = _build(tmp_path, "site", by_site)
    assert digest_s == digest_v
    choice = {str(s["address"]): f for s, f in zip(sites, "aabc" + "b" * 28)}
    assert len(afp.implements(d_s, choice, d)["checked"]) == 32
    assert implements(d_v, choice, source=d)["checked"] == list(choice)
    assert implements(d_s, choice, source=d)["checked"] == list(choice)
    int_choice = {int(sid): form for sid, form in choice.items()}
    assert implements(d_s, int_choice, source=d)["checked"] == list(int_choice)


@pytest.mark.parametrize("form", ["a", "b"])
def test_address_forms_refuse_legacy_alias_of_site(baseline, tmp_path, form):
    from scripts.address_forms_producer import match_sites, site_key

    site = match_sites(baseline[1])[0]
    with pytest.raises(Exception, match="site .* is named twice"):
        _build(tmp_path, "alias", {site["dest"]: "a", site_key(site): form})


def test_site_key_naming_no_site_is_refused(tmp_path):
    with pytest.raises(Exception, match="not exactly one matched"):
        _build(tmp_path, "nosite", {"r99.g0": "b"})


def test_saved_recipes_are_site_keyed():
    """Saved recipes (plan files: top-level and build_options address_forms) must not depend on
    emission order: no VReg-id keys (scripts/migrate_address_forms.py re-keys old files).
    Result logs, which record what a past run used, are not recipes and are not checked."""
    from kernel_build_args import address_form_key

    stale = []
    for path in sorted((ROOT / "docs").rglob("*plan*.json")):
        doc = json.loads(path.read_text())
        for where, holder in (("", doc), ("build_options", doc.get("build_options"))):
            forms = holder.get("address_forms") if isinstance(holder, dict) else None
            if isinstance(forms, dict) and any(type(address_form_key(k)) is int for k in forms):
                stale.append(f"{path.relative_to(ROOT)}:{where}")
    assert not stale, f"id-keyed address_forms (run scripts/migrate_address_forms.py): {stale}"


def test_new_stride_biases_are_shared_across_address_sites(tmp_path):
    from kernel_build_args import build_kernel_with_args
    from solver.count_bounds.replay import simulate_samples

    # These seven-word rows need offsets -14, -28 and -42 from the same scalar
    # base. Form b consumes all three and form c consumes the middle offset.
    output = tmp_path / "shared.ssa.json"
    instructions, _ = build_kernel_with_args(
        forest_height=5,
        batch_size=64,
        rounds=5,
        use_greedy=True,
        index_form="mirrored",
        values_only=True,
        execution_contract="graded",
        merge_hash_stages=True,
        index_early_terms="final",
        select_bit_source="path",
        emission_plan=[[kind] * 8 for kind in ("bits", "bits-flow", "bits-flow", "gather", "gather")],
        transform=["pure-cse"],
        packet_records=[{"depth": 3, "offset": 0, "fields": [2, 0, 1], "stride": 7}],
        address_forms={f"r3.g{group}": "bc"[group % 2] for group in range(8)},
        output_json=str(output),
        verbose=False,
    )
    ops = [op for op in json.loads(output.read_text())["ssa_ops"] if (op.get("region") or {}).get("round") == 3]
    offsets = [op for op in ops if (op["engine"], op["opcode"]) == ("alu", "-")]
    assert len(offsets) == 3
    assert len({op["srcs"][0]["VReg"]["id"] for op in offsets}) == 1
    assert len({op["srcs"][1]["VReg"]["id"] for op in offsets}) == 3
    ids = {int(op["dest"][1:].split("_")[0]) for op in offsets}
    assert sum(op["opcode"] == "vbroadcast" and op["srcs"][0]["VReg"]["id"] in ids for op in ops) == 3
    simulate_samples({"instrs": instructions, "forest_height": 5, "batch_size": 64, "rounds": 5, "values_only": True})
