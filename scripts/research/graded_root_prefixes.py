"""Compile cold-root prefixes of the graded h10/b256 kernel and replay both ABIs."""

import argparse
from collections import defaultdict
from copy import deepcopy
import hashlib
import json
from pathlib import Path
import random

import problem
from generate_ssa_kernel import save_kernel_to_json
from kernel_build_args import build_kernel_with_args
from scripts.address_forms_producer import implements, match_sites, rematch_packet_addresses
from scripts.emission_encoded_gather_choices import unplaced_graph
from solver.count_bounds.replay import ReplayFailure, memory_matches
from solver.emission_plan import expand_plan, plan_document
from upstream.tests import frozen_problem
from verification.kernel_dataflow import check, format_report

ROOT = Path(__file__).resolve().parents[2]
SEED = ROOT / "docs/studies/stage1-graded-address-895-plan.json"
HEIGHT, GROUPS, BATCH = 10, 32, 256
SEEDS = (1, 7, 123, 9241)
ENGINES = ("alu", "valu", "load", "store", "flow")
BANK = "packet-grandchild-bank"
PREFIX_FIELDS = ("pack_xor_prefix", "two_bit_path_prefix", "deep_pointer_prefix", "packet_address_reuse_prefix")


def prefix_options(seed, rounds):
    """Resize round and visit selectors without changing their meaning."""
    options = dict(seed, rounds=rounds)
    for key in PREFIX_FIELDS:
        options[key] = seed[key][:rounds]
    visits = 1 + (rounds - 5) // (HEIGHT + 1)
    options["shallow_packet_groups"] = seed["shallow_packet_groups"][:visits]
    return options


def variants(seed, rounds):
    options = prefix_options(seed, rounds)
    if rounds == 16:
        return {"incumbent": options}

    # The incumbent R8 pointer start needs a successor at R9. The R8 carry,
    # and flow bias depend on that start. Rematch graph-local R3 address forms below.
    options.update(
        deep_pointer_mode="off", deep_pointer_prefix=None, packet_address_flow_bias=False, address_forms=None
    )
    if rounds == 9:
        options["packet_address_reuse_prefix"][8] = 0
    two_level = dict(options, packet_levels=2, packet_third_level_groups=None)
    result = {}
    if rounds == 9:
        for cap in (32, 0, 1, 8, 16):
            result["bank-" + str(cap) if cap else "three-level-scratch"] = dict(
                options, packet_grandchild_bank_limit=cap
            )
    result["two-level"] = dict(two_level, packet_grandchild_bank_limit=0)
    if rounds == 7:
        result["two-level-default-addresses"] = result["two-level"]
        result["two-level-bank-request"] = two_level
    if rounds == 9:
        result["two-level-r7-pointer"] = dict(
            result["two-level"], deep_pointer_mode="window-flow", deep_pointer_prefix=[0] * 7 + [GROUPS, 0]
        )
    result["deep-gathers"] = dict(result["two-level"], packet_groups=0, packet_address_reuse_prefix=[0] * rounds)
    return result


def native_args(rows, options):
    return dict(options, forest_height=HEIGHT, batch_size=BATCH, emission_plan=rows, verbose=False)


def refusal_checks(rows, seed, rounds, out):
    """Ask the native compiler why the archived choices cannot be reused verbatim."""
    if rounds == 16:
        return {}
    resized = prefix_options(seed, rounds)
    repaired = variants(seed, rounds)["two-level" if rounds == 7 else "bank-32"]
    checks = {
        "resized-incumbent": resized,
        "flow-bias-without-r8-carry": dict(repaired, packet_address_flow_bias=True),
        "stale-address-form-vregs": dict(repaired, address_forms=seed["address_forms"]),
    }
    refusals = {}
    for name, options in checks.items():
        try:
            unplaced_graph(native_args(rows, options), out / f"r{rounds}-{name}.probe.json")
        except ValueError as exc:
            refusals[name] = str(exc)
        else:
            raise AssertionError(f"R{rounds} unexpectedly accepted {name}")
    return refusals


def rematch_variant(rows, options, name, out, archived_forms):
    """Rediscover the surviving archived R3 sites and encode their new VReg IDs."""
    graph = unplaced_graph(native_args(rows, options), out / f"{name}.discovery.ssa.json")
    available = {(site["region"]["round"], site["region"]["group"]) for site in match_sites(graph)}
    selected = {key: form for key, form in archived_forms.items() if key in available}
    missing = sorted(archived_forms.keys() - selected.keys())
    if not selected:
        return options, None, missing
    _, encoding, mapped = rematch_packet_addresses(graph, None, selected)
    return options | mapped, (encoding, graph), missing


def check_frame(instrs, rounds, seeds=SEEDS):
    """Compare every graded value and every protected memory word to the simple reference."""
    samples = []
    state = random.getstate()
    try:
        for seed in seeds:
            random.seed(seed)
            tree = problem.Tree.generate(HEIGHT)
            inputs = problem.Input.generate(tree, BATCH, rounds)
            expected = deepcopy(inputs)
            problem.reference_kernel(tree, expected)
            for model in (frozen_problem, problem):
                mem = model.build_mem_image(tree, inputs)
                index, values = mem[5:7]
                # Exercise restoration even for the extended ABI's normally zero tail.
                tail = values + BATCH
                mem[tail:] = [0xA5A50000 + i for i in range(len(mem) - tail)]
                wanted = mem[:]
                wanted[values:tail] = expected.values
                machine = model.Machine(mem, instrs, model.DebugInfo(scratch_map={}), n_cores=model.N_CORES)
                machine.enable_pause = False
                machine.enable_debug = False
                machine.run()
                if machine.mem[values:tail] != expected.values:
                    raise ReplayFailure(f"header {mem[4]}, seed {seed}: graded values differ")
                if not memory_matches(machine.mem, wanted, index, values, values_only=True):
                    raise ReplayFailure(f"header {mem[4]}, seed {seed}: protected frame differs")
                samples.append(
                    dict(
                        header=mem[4],
                        seed=seed,
                        cycles=machine.cycle,
                        values_checked=BATCH,
                        protected_words=len(mem) - 2 * BATCH,
                    )
                )
    finally:
        random.setstate(state)
    return samples


def bank_groups(graph):
    """Identify scheduled R7 bank sites by their 32 scalar stores and later reload."""
    stores = defaultdict(list)
    reloads = defaultdict(list)
    lowered = {op["id"]: op for op in graph["ops"] if op["opcode"] in {"store", "vload"}}
    for op in graph["ssa_ops"]:
        region = op.get("region") or {}
        if region.get("round") != 7 or region.get("group") is None:
            continue
        group = region["group"]
        if op["opcode"] == "store":
            stores[group].append(lowered[op["id"]]["cycle"])
        if op["opcode"] == "vload":
            reloads[group].append(lowered[op["id"]]["cycle"])
    for group, cycles in stores.items():
        if len(cycles) != 32 or len(reloads[group]) != 1 or max(cycles) >= reloads[group][0]:
            raise AssertionError(f"R7 group {group} needs 32 scheduled bank stores before its reload")
    return sorted(stores)


def write(path, data):
    path.write_text(json.dumps(data, indent=2) + "\n")


def measure(rows, options, rounds, label, out, address_check=None):
    name = f"r{rounds}-{label}"
    ssa = out / f"{name}.ssa.json"
    instrs, stats = build_kernel_with_args(output_json=str(ssa), **native_args(rows, options))
    if stats["budget_exceeded"] or stats["relaxed_scratch"] or stats["execution_contract"] != "graded":
        raise AssertionError(f"{name} is not a legal graded schedule")
    if any(
        engine not in ENGINES or len(ops) > problem.SLOT_LIMITS[engine]
        for bundle in instrs
        for engine, ops in bundle.items()
        if engine != "debug"
    ):
        raise AssertionError(f"{name} exceeds machine issue limits")
    if any(
        slot[0] in {"pause", "halt", "jump", "jump_indirect", "cond_jump", "cond_jump_rel"}
        for bundle in instrs
        for slot in bundle.get("flow", ())
    ):
        raise AssertionError(f"{name} is not a pause-free linear tape")

    samples = check_frame(instrs, rounds)
    graph = json.loads(ssa.read_text())
    if address_check:
        encoding, baseline = address_check
        implements(graph, encoding, baseline)
    banks = bank_groups(graph)
    applied = dict(stats["transform_sites"])
    if len(banks) != applied.get(BANK, 0):
        raise AssertionError(f"{name} bank site count disagrees with physical SSA: {applied}, {banks}")
    kernel = out / f"{name}.kernel.json"
    save_kernel_to_json(instrs, kernel, HEIGHT, BATCH, rounds, SEEDS[0], values_only=True)
    report = check(json.loads(kernel.read_text()), graph)
    if not report.ok:
        raise AssertionError(format_report(report))
    write(out / f"{name}.plan.json", plan_document(rows, HEIGHT, build_options=options))
    return dict(
        rounds=rounds,
        variant=label,
        cycles=max(row["cycles"] for row in samples),
        scheduled_cycles=stats["cycles"],
        peak_live=stats["peak_live"],
        max_addr=stats["max_addr"],
        checkout_revision=graph["git_sha"],
        slots={engine: sum(len(bundle.get(engine, ())) for bundle in instrs) for engine in ENGINES},
        transform_sites=applied,
        r7_bank_groups=banks,
        deep_pointer_starts=list(stats["deep_pointer_selected"]),
        address_forms_checked=len(address_check[0]) if address_check else 0,
        samples=samples,
        dataflow=format_report(report).splitlines()[1].strip(),
        instruction_sha256=hashlib.sha256(
            json.dumps(instrs, sort_keys=True, separators=(",", ":")).encode()
        ).hexdigest(),
    )


def archived_address_choices(access, options, out):
    graph = unplaced_graph(
        native_args(access, dict(options, address_forms=None)), out / "r16-address-discovery.ssa.json"
    )
    forms = {int(key): form for key, form in options["address_forms"].items()}
    site_forms, encoding, _ = rematch_packet_addresses(graph, forms, {})
    return site_forms, (encoding, graph)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--rounds", nargs="+", choices=(7, 9, 16), default=(7, 9, 16), type=int)
    args = parser.parse_args()
    args.out.mkdir(parents=True, exist_ok=True)

    seed = json.loads(SEED.read_text())
    access = expand_plan(seed, 16, GROUPS, HEIGHT)
    archived = seed["build_options"]
    site_forms, incumbent_check = archived_address_choices(access, archived, args.out)
    results = {
        "forest_height": HEIGHT,
        "batch_size": BATCH,
        "seed_plan": str(SEED.relative_to(ROOT)),
        "execution_contract": "graded",
        "archived_address_forms": {f"{r}:{g}": form for (r, g), form in sorted(site_forms.items())},
        "refusals": {},
        "measurements": [],
    }
    for rounds in args.rounds:
        rows = expand_plan(access[:rounds], rounds, GROUPS, HEIGHT)
        results["refusals"][rounds] = refusal_checks(rows, archived, rounds, args.out)
        for label, options in variants(archived, rounds).items():
            if rounds == 16:
                address_check, missing = incumbent_check, []
            elif label == "two-level-default-addresses":
                address_check, missing = None, []
            else:
                options, address_check, missing = rematch_variant(
                    rows, options, f"r{rounds}-{label}", args.out, site_forms
                )
            result = measure(rows, options, rounds, label, args.out, address_check)
            result["unmatched_archived_address_sites"] = len(missing)
            result["changed_build_options"] = {
                key: value for key, value in options.items() if value != archived.get(key)
            }
            results["measurements"].append(result)
            write(args.out / "results.json", results)
            print(
                f"{rounds:2} {label:22} {result['cycles']:4} cycles"
                f"  {result['peak_live']:4} live  {len(result['r7_bank_groups']):2} R7 banks",
                flush=True,
            )


if __name__ == "__main__":
    main()
