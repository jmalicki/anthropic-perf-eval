#!/usr/bin/env python3
"""Re-key saved address-form maps from destination VReg ids to sites ("r<round>.g<group>").

    uv run python -m scripts.migrate_address_forms PLAN.json [PLAN.json ...] [--check]

A legacy ``address_forms`` map names each three-bit packet address site by the destination VReg
id of its address op, which any emission change that renumbers ids invalidates. The stable key is
the site's (round, group) (scheduler_rs transform/address_forms.rs, ``AddressFormKey::Site``).

For each plan file this builds the plan with ``address_forms`` off (the graph the map was
captured on: the program after every transform, before the forms), matches the address sites
(``scripts.address_forms_producer.match_sites``), and rewrites every id-keyed map in the file
(top level, ``build_options``) through ``to_site_keys``. Files with no id-keyed map are left
untouched. ``--check`` only reports. Needs the scheduler_rs extension (a build slot).

Must run on the emission the maps were captured on (before an emission change that renumbers
ids); afterwards the site-keyed files are valid across such changes.
"""

from __future__ import annotations

import argparse
import copy
import json
import tempfile
from pathlib import Path

from kernel_build_args import address_form_key


def _id_keyed(forms) -> bool:
    return bool(forms) and any(type(address_form_key(k)) is int for k in forms)


def _graph(plan: dict) -> dict:
    from kernel_build_args import build_kernel_with_args
    from solver.emission_plan import expand_plan

    opts = copy.deepcopy(plan.get("build_options", {}))
    opts["address_forms"] = None
    rounds = plan.get("rounds") or opts.get("rounds", 16)
    groups = plan.get("groups") or opts.get("batch_size", 256) // 8
    height = plan.get("forest_height") or opts.get("forest_height", 10)
    with tempfile.TemporaryDirectory() as tmp:
        out = Path(tmp) / "graph.ssa.json"
        build_kernel_with_args(
            emission_plan=expand_plan(plan, rounds, groups, height), verbose=False, output_json=str(out), **opts
        )
        return json.loads(out.read_text())


def migrate(path: Path, check: bool) -> str:
    from scripts.address_forms_producer import to_site_keys

    doc = json.loads(path.read_text())
    holders = [h for h in (doc, doc.get("build_options")) if isinstance(h, dict) and _id_keyed(h.get("address_forms"))]
    if not holders:
        return f"{path}: no id-keyed address_forms"
    if check:
        return f"{path}: {len(holders)} id-keyed map(s) to migrate"
    graph = _graph(doc)
    for h in holders:
        h["address_forms"] = to_site_keys(h["address_forms"], graph)
    path.write_text(json.dumps(doc, indent=2) + "\n")
    return f"{path}: migrated {len(holders)} map(s)"


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("plans", nargs="+", type=Path)
    ap.add_argument("--check", action="store_true")
    a = ap.parse_args()
    for p in a.plans:
        print(migrate(p, a.check))


if __name__ == "__main__":
    main()
