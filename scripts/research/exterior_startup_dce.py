"""Reprice native startup after the sampled deep and shallow issue unions."""

import argparse
from collections import defaultdict
import gzip
import hashlib
import json
from pathlib import Path

from problem import SLOT_LIMITS
from scripts.research.coissue_dual_header import compose_arms
from scripts.research.d5_d9_boundary import terminal_gathers
from scripts.research.d5_d9_slot_budget import fixed_cut
from scripts.research.prove_woven_native import decoded_linear
from scripts.research.ssa_slot_cut import IssuedGraph, backward_reach, work
from scripts.research.whole_tape_ownership import (
    encode_membership,
    observe,
    partitions,
    physical,
    site_digest,
    woven_origin_map,
)
from verification.kernel_dataflow import _execute, _WrittenMemory
from verification.memory_alias import AliasTerms

BEST = ["prefix012", "prefix34", "wrap11_13", "late14_15"]


def source_graph(prefix):
    kernel = json.loads(Path(f"{prefix}.kernel.json").read_bytes())
    source = json.loads(Path(f"{prefix}.ssa.json").read_bytes())
    return kernel, IssuedGraph(kernel, source)


def bound_native_arms(arms, recipes, woven):
    bindings, decoded = {}, {}
    for header in (7, 8):
        kernel, graph = source_graph(arms / str(header))
        recipe = json.loads((recipes / f"header-{header}.json").read_bytes())
        mapping, _, _, program = woven_origin_map(graph, kernel, recipe)
        bindings[header] = kernel, graph, mapping
        decoded[header] = decoded_linear(program)
    reconstructed, _, _ = compose_arms(decoded, SLOT_LIMITS)
    if reconstructed != woven:
        raise ValueError("source-to-woven issue mapping does not reconstruct the guarded tape")
    return bindings


def literal_identity(graph, site):
    op = graph.model.ssa[graph.owner[site]]
    if op["opcode"] != "const_choice":
        raise ValueError("repriced site is not a source literal")
    info = op.get("source_info") or {}
    return (info.get("round"), info.get("group"), info.get("phase"), op["srcs"][0]["Imm"])


def literal_support(graph, actual, bindings):
    """Keep both the credited identities and their actual alternate operands."""
    old, new = set(), set()
    for name, src, dst in bindings:
        src, dst = tuple(src), tuple(dst)
        if literal_identity(graph, src) != tuple(name) or literal_identity(actual, dst) != tuple(name):
            raise ValueError("literal receipt does not bind both source versions")
        old.add(src)
        new.add(dst)
    if len(old) != len(new) or len(old) != len(bindings):
        raise ValueError("literal price contains duplicate identities")
    covered, _ = backward_reach(actual.parents, new)
    support = set()
    for site in covered - new:
        owner = actual.owner[site]
        (src,) = graph.by_owner[owner]
        if literal_identity(graph, src) != literal_identity(actual, site):
            raise ValueError("literal dependency has no identical original producer")
        support.add(src)
    return old, support, {k: work(new)[k] - work(old)[k] for k in work(old)}


def membership(row, field, index):
    return {
        tuple(site)
        for group in row["membership"][field]
        if int(group["mask"], 16) >> index & 1
        for site in group["issues"]
    }


def price_startup(parents, eligible, removed, protected):
    """Keep the startup cone of every surviving native reader or borrowed source."""
    if protected & removed:
        raise ValueError("replacement has retired an outstanding native import")
    if removed - parents.keys():
        raise ValueError("old cut names a missing issue")
    eligible = eligible - removed - protected
    roots = {
        source
        for site, sources in parents.items()
        if site not in removed and site not in eligible
        for source in sources
        if source in eligible
    }
    live, _ = backward_reach({site: parents[site] & eligible for site in eligible}, roots)
    return eligible - live


def join_native_parents(ledger, graph, mapped, scalar_d10=None):
    sites = set(ledger.capture["slots"])
    parents = {site: set() for site in sites}
    scalar_d10 = scalar_d10 or {}
    for word, ancestors in ledger.parents.items():
        if word[:3] in scalar_d10:
            if word[3] != scalar_d10[word[:3]]:
                continue
            address, _, _, _, stored, _ = ledger.capture["load_address"][word]
            if stored is not None or not ledger.capture["memory"][4] <= address < ledger.capture["memory"][5]:
                raise ValueError("the scalar terminal port is not an original tree word")
        parents[word[:3]].update(p[:3] for p in ancestors)
    # The fixed arm's physical scratch reads are independent of its inputs.
    # Add every original compiler memory RAW edge to cover other memory paths.
    for source, consumer in graph.memory:
        a, b = mapped[source], mapped[consumer]
        if a not in sites or b not in sites:
            raise ValueError("native memory edge escaped the woven schedule")
        if b not in scalar_d10:
            parents[b].add(a)
    return parents


def check_store_effects(kernel, header, slots):
    """Prove retired native store addresses are inside the disposable Index array."""
    if not slots:
        return {}
    idx = header + 2047
    values = idx + 256
    shape = (16, 2047, 256, 10, header, idx, values)
    if header == 8:
        shape += (values + 256,)
    terms = AliasTerms()
    memory = _WrittenMemory(terms, shape)
    zero = terms.const(0)
    scratch = {}
    result = {}
    for tick, bundle in enumerate(kernel["instrs"][: max(site[0] for site in slots) + 1]):
        writes = {}
        stores = []

        def source(word):
            return scratch.get(word, zero)

        for engine, row in bundle.items():
            for i, slot in enumerate(row):
                if engine == "store":
                    opcode, address, value = slot
                    width = 8 if opcode == "vstore" else 1
                    start = source(address)
                    for lane in range(width):
                        addr = terms.binop("+", start, terms.const(lane))
                        stores.append((addr, source(value + lane), width == 1))
                    key = tick, engine, i
                    if key in slots:
                        bases = memory.destinations(start, width == 1)
                        words = [base + lane for base in bases for lane in range(width)]
                        if not all(idx <= word < values for word in words):
                            raise ValueError("deleted store may write a protected word")
                        result[key] = words
                else:
                    effect = _execute(terms, source, engine, slot, memory.load)
                    if effect:
                        words, values_written, _ = effect
                        writes.update(zip(words, values_written))
        scratch.update(writes)
        for address, value, scalar in stores:
            memory.store(address, value, scalar)
    if result.keys() != slots:
        raise ValueError("a retired startup store lacks an address proof")
    return result


def analyze(archive, woven, arms, recipes, literals, *, export_membership=False, scalar_d10=False):
    answers = {}
    stable, required_users, store_proofs = defaultdict(list), defaultdict(list), {}
    for h, (kernel, graph, mapping) in bound_native_arms(arms, recipes, woven).items():
        scalar = {}
        if scalar_d10 and h == 7:
            scalar = {mapping[tap.load]: tap.lane for tap in terminal_gathers(graph, fixed_cut(graph))}
            if len(scalar) != 256:
                raise ValueError("scalar arm needs all 256 audited payload lanes")
        receipt = json.loads((literals / f"credit-final-{h}.json").read_bytes())
        key = f"../captures/{h}-0,1-fma0-alu-first"
        _, actual = source_graph(literals / "captures" / f"{h}-0,1-fma0-alu-first")
        bindings = receipt["audit"][key]["literal_bindings"]
        reserved, support, delta = literal_support(graph, actual, bindings)
        if delta != receipt["audit"][key]["literals"]:
            raise ValueError("actual literal price disagrees with its earlier receipt")
        literals_kept = {mapping[site] for site in reserved | support}
        deep_reuse = {mapping[35, "load", 0], mapping[35, "load", 1], mapping[36, "load", 0]} if h == 7 else set()
        for seed in archive["seeds"]:
            row = archive["trials"][str(seed)][str(h)]
            ledger = observe(woven, 895, seed, h)
            parents = join_native_parents(ledger, graph, mapping, scalar)
            control = physical(ledger.roots["control"])
            adapters = {
                source[:3]
                for r in (8, 9)
                for node in ledger.corrections[r]
                for source in ledger.parents[node]
                if source not in ledger.hashes
            }
            partition = partitions(ledger)
            eligible = set().union(*(sites for names, sites in partition.items() if names[0] == "setup"))
            deep = set(map(tuple, row["native_deep_issues"]))
            held = deep_reuse | literals_kept | control | adapters
            pairs = []
            raw_walks = []
            for index, trial in enumerate(row["trials"]):
                removed = deep | membership(row, "released_original", index)
                raw = {mapping[tuple(pair["retained_native"])] for pair in trial.get("same_original_tree_vectors", ())}
                # Grant the original-word loan only when holding its producer.
                kept = held | raw
                released = price_startup(parents, eligible, removed, kept)
                without_shallow = price_startup(parents, eligible, removed, held)
                if released & (removed | kept) or released - without_shallow:
                    raise ValueError("startup credit overlaps a preexisting claim")
                remaining = parents.keys() - removed - released
                if any(parents[user] & released for user in remaining):
                    raise ValueError("retired startup output still has a retained reader")
                protected = [
                    address
                    for token, (address, _, _) in ledger.capture["stores"].items()
                    if token[:3] in released
                    and not ledger.capture["memory"][5] <= address < ledger.capture["memory"][6]
                ]
                if protected:
                    raise ValueError("startup writer owns words outside the disposable Index array")
                credit = work(released)
                slack = trial["hybrid_slack_with_original_tree_reuse"]
                result = {
                    "sections": trial["sections"],
                    "startup_credit": credit,
                    "credit_without_shallow_reuse": work(without_shallow),
                    "remaining": {name: value + credit[name] for name, value in slack.items()},
                    "setup_sites_sha256": site_digest(released),
                    "retired_by_owner_mask": [
                        {"owners": names, "work": work(sites & released)}
                        for names, sites in sorted(partition.items(), key=lambda item: str(item[0]))
                        if sites & released
                    ],
                }
                if export_membership:
                    result["setup_issues"] = sorted(released)
                    raw_walks.append({"site": index, "held_shallow_sources": sorted(raw)})
                pairs.append(result)
                if trial["sections"] == BEST:
                    stable[h].append(released)
                    required_users[h].append(
                        {
                            (producer, reader)
                            for reader, inputs in parents.items()
                            if reader not in removed
                            for producer in inputs & released
                        }
                    )
            result = {
                "literal_binding_reservations": sorted(literals_kept),
                "held_adapter_producers": sorted(adapters),
                "held_control": sorted(control),
                "held_deep_raw_sources": sorted(deep_reuse),
                "trials": pairs,
            }
            if export_membership:
                result["membership"] = encode_membership(pairs, "setup_issues")
                result["raw"] = raw_walks
            answers.setdefault(seed, {})[h] = result
        original_stores = {
            original
            for original, site in mapping.items()
            if site[1] == "store" and any(site in scope for scope in stable[h])
        }
        store_proofs[h] = [
            {"site": mapping[site], "addresses": targets}
            for site, targets in check_store_effects(kernel, h, original_stores).items()
        ]
    intersection = {h: set.intersection(*rows) for h, rows in stable.items()}
    for h, result in intersection.items():
        # A common subset must still close dependencies when a word that
        # happened to be dead on only one path is preserved on every path.
        links = set().union(*required_users[h])
        while held := {producer for producer, reader in links if producer in result and reader not in result}:
            result.difference_update(held)
    return {
        "schema": "whole-tape-exterior-startup/v1",
        "trials": answers,
        "requires_frozen_scalar_d10": scalar_d10,
        "best_store_effects": store_proofs,
        "best_common_dce_sites": {h: sorted(sites) for h, sites in intersection.items()},
        "best_common_setup_work": {h: work(sites) for h, sites in intersection.items()},
        "best_per_path_setup_work": {h: [work(sites) for sites in rows] for h, rows in stable.items()},
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("stage1_receipt", type=Path)
    parser.add_argument("woven", type=Path)
    parser.add_argument("--arms", type=Path, required=True)
    parser.add_argument("--recipes", type=Path, required=True)
    parser.add_argument("--literal-evidence", type=Path, required=True)
    parser.add_argument("--export-membership", action="store_true")
    parser.add_argument("--scalar-d10", action="store_true", help="use the proved frozen scalar leaf endpoint")
    args = parser.parse_args()
    with gzip.open(args.stage1_receipt, "rt") as stream:
        archive = json.load(stream)
    woven = json.loads(args.woven.read_bytes())["instrs"]
    if hashlib.sha256(json.dumps(woven, separators=(",", ":")).encode()).hexdigest() != archive["woven_sha256"]:
        raise ValueError("ownership receipt names a different woven tape")
    print(
        json.dumps(
            analyze(
                archive,
                woven,
                args.arms,
                args.recipes,
                args.literal_evidence,
                export_membership=args.export_membership,
                scalar_d10=args.scalar_d10,
            ),
            indent=2,
        )
    )


if __name__ == "__main__":
    main()
