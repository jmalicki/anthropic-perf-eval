"""Compare fixed original-tree load values in a public setup and the 895 exterior."""

import argparse
from collections import defaultdict
import json
from pathlib import Path

from scripts.research.d5_d9_slot_budget import fixed_cut, read
from scripts.research.public_d5_d9_cone import PINS
from scripts.research.ssa_slot_cut import IssuedGraph
from verification.memory_alias import MemLayout, SymbolicKernel


class LocalHeader(MemLayout):
    @property
    def forest_p(self):
        return 8

    def header(self):
        return [*super().header(), self.size]


def retained_tree_loads(prefix, header):
    kernel, sha = read(Path(f"{prefix}.kernel.json"))
    source, ssa_sha = read(Path(f"{prefix}.ssa.json"))
    graph = IssuedGraph(kernel, source)
    cut = fixed_cut(graph)
    layout = (MemLayout if header == 7 else LocalHeader).from_metadata(kernel)
    lifted = SymbolicKernel(kernel["instrs"], layout).run()
    keys = list(graph.slots)
    if len(keys) != len(lifted.ops) or any(
        keys[op.index][:2] != (op.cycle, op.engine) or graph.slots[keys[op.index]] != op.slot for op in lifted.ops
    ):
        raise ValueError("symbolic lift does not bind exactly to the issued tape")
    reaching_store = {(load, lane) for _, _, load, lane, _ in lifted.flows}
    lane_index = defaultdict(int)
    trees = defaultdict(set)
    possible_extra = set()
    unresolved = set()
    # Include any load that could overlap the displaced D5–D8 source words,
    # even if a written version may reach it. This overestimates free words.
    scope = set(range(layout.forest_p + 31, layout.forest_p + 511))
    for event in lifted.events:
        slot = keys[event.op]
        if event.kind != "load" or slot not in cut.retained:
            continue
        lane = lane_index[event.op]
        lane_index[event.op] += 1
        address = lifted.terms.const_value(event.addr)
        if address is None:
            candidates = lifted.vsets.get(event.addr)
            if candidates is None:
                unresolved.add(slot)
            else:
                possible_extra.update(scope & candidates)
        if address is not None and layout.region(address) == "tree":
            if (event.op, lane) not in reaching_store:
                trees[slot].add(address - layout.forest_p)
            elif address in scope:
                possible_extra.add(address)
    return {
        "header": header,
        "kernel_sha256": sha,
        "ssa_sha256": ssa_sha,
        "potential_additional_tree_words": sorted(word - layout.forest_p for word in possible_extra),
        "unresolved_dynamic_loads": sorted(unresolved),
        "loads": [{"slot": key, "tree_words": sorted(nodes)} for key, nodes in sorted(trees.items())],
    }


def cover_starts(words, width):
    """Minimum unconstrained contiguous windows covering fixed word addresses."""
    starts = []
    for word in sorted(words):
        if not starts or word >= starts[-1] + width:
            starts.append(word)
    return starts


def compare(public, native):
    tree_loads = {tuple(row["slot"]): set(row["tree_words"]) for row in native["loads"]}
    available = set().union(*tree_loads.values())
    source_kind = defaultdict(int)
    shapes = []
    matched = []
    for row in public["setup_loads"]:
        lanes = row.get("lanes", ())
        site = (row["pc"], row["load_slot"])
        if not lanes:
            source_kind["const"] += 1
            continue
        if all(lane["region"] == "tree" and lane["original_fixed"] for lane in lanes):
            source_kind["original_tree"] += 1
            words = {lane["address"] - 7 for lane in lanes}
            whole = sorted(slot for slot, nodes in tree_loads.items() if words <= nodes)
            if words & available:
                matched.append(
                    {
                        "donor_slot": site,
                        "donor_tree_words": sorted(words),
                        "identical_words": sorted(words & available),
                        "covering_native_slots": whole,
                        "all_words_across_native_slots": words <= available,
                    }
                )
            shapes.append({"donor_slot": site, "tree_words": sorted(words)})
        else:
            source_kind["written_version_or_unproved"] += 1
    demanded = {word for row in shapes for word in row["tree_words"]}
    warm = set(public["warm_original_tree_words"])
    dynamic = set(native.get("potential_additional_tree_words", ()))
    unpaid = demanded - available - dynamic - warm
    raw_floor = cover_starts(unpaid, 8)
    if native["unresolved_dynamic_loads"]:
        return {
            "seed": public["seed"],
            "setup_load_sources": dict(source_kind),
            "original_word_overlaps": matched,
            "demanded_original_words": len(demanded),
            "unresolved_native_reads": len(native["unresolved_dynamic_loads"]),
        }
    return {
        "seed": public["seed"],
        "setup_load_sources": dict(source_kind),
        "donor_original_tree_loads": shapes,
        "original_word_overlaps": matched,
        "demanded_original_words": len(demanded),
        "matched_native_words": sorted(demanded & available),
        "matched_warm_words": sorted(demanded & warm),
        "extra_possible_native_words": sorted(demanded & dynamic),
        "minimum_extra_original_tree_loads": len(raw_floor),
        "minimum_window_starts": raw_floor,
        "warm_plus_minimum_extra_original_tree_loads": public["warm_with_d10_starts"]["load"] + len(raw_floor),
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("public", type=Path, help="frozen 861 JSON report with --setup-loads")
    parser.add_argument("native", type=Path, help="native prefix before .kernel.json and .ssa.json")
    parser.add_argument("--header", required=True, type=int, choices=(7, 8))
    args = parser.parse_args()
    native = retained_tree_loads(args.native, args.header)
    public = json.loads(args.public.read_bytes())
    if public["instruction_sha256"] != PINS[861]:
        raise ValueError("setup receipt must describe the pinned public 861 donor")
    print(
        json.dumps(
            {
                "instruction_sha256": public["instruction_sha256"],
                "native": native,
                "comparison": [compare(run, native) for run in public["runs"]],
            },
            indent=2,
        )
    )


if __name__ == "__main__":
    main()
