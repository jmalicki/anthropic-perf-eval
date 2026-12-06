"""Count reaching R6 flag issues and test two explicit free-control cuts on public 861."""

import argparse
from collections import Counter
import json
from pathlib import Path

from scripts.research.d5_d9_reload_frontier import Donor, bind_861
from scripts.research.public_d5_d9_cone import closure, trace


def audit(path, seed):
    donor = Donor(path, 861, seed)
    lanes = [lane for group in bind_861(donor) for lane in group]
    flags = {lane.flag6 for lane in lanes}
    pointers = {lane.pointer for lane in lanes}
    if len(flags) != 256 or len(pointers) != 256:
        raise ValueError("incomplete R6 flag or R7 pointer identities")
    if any(flag[1] != "alu" or donor.op(flag)[0] != "&" or donor.operands[flag][1][2] != 1 for flag in flags):
        raise ValueError("unexpected parity encoding")

    ledger = {}
    trace(donor.tape, 861, seed, capture=ledger, all_select_arms=True, ledger_only=True)
    parents = ledger["parents"]
    jump_roots = {(*slot, 0) for slot in ledger["targets"]}
    if any(flags.intersection(parents[jump]) for jump in jump_roots):
        raise ValueError("a flag directly feeds an indirect jump")
    effects = {token for token in parents if token[1] in ("load", "store")}
    effects.update(ledger["memory_versions"].values())
    consumers = {}
    for token, operands in donor.operands.items():
        for index, (_, source, _) in enumerate(operands):
            if source in flags:
                if donor.op(token)[0] != "vselect" or index != 0:
                    raise ValueError("an independent exact-value observer was found")
                consumers[token] = source
    if set(consumers.values()) != flags:
        raise ValueError("missing flag read")
    read_versions = {source for operands in donor.operands.values() for _, source, _ in operands if source is not None}
    route = closure(donor.parents, pointers, {lane.flag5 for lane in lanes})
    if (route & flags) != {flag for flag in flags if donor.values[flag]}:
        raise ValueError("observed winning pointer route and bit polarity differ")
    no_late_dispatch = closure(parents, effects, jump_roots)
    free_route = {
        token: tuple(value for value in reads if value != consumers.get(token)) for token, reads in parents.items()
    }
    live_with_free_route = closure(free_route, effects | jump_roots, set())
    mask = {donor.operand(flag, 1) for flag in flags}
    final = ledger["memory_versions"]
    values_start = donor.memory[6]
    index_start = donor.memory[5]
    roots_after_pointer_cut = {
        "values": [root for address, root in final.items() if values_start <= address < values_start + 256],
        "indices": [root for address, root in final.items() if index_start <= address < values_start],
        "header_and_tree": [root for address, root in final.items() if address < index_start],
        "jump_targets": jump_roots,
        "all_original_memory_effects": effects,
    }
    return {
        "seed": seed,
        "parity_alu_issues": len({flag[:3] for flag in flags}),
        "useful_parity_lanes": len(flags),
        "predicate_vselect_issues": len({token[:3] for token in consumers}),
        "physical_vselect_lanes": 8 * len({token[:3] for token in consumers}),
        "explicit_flag_reads": len(consumers),
        "per_flag_condition_reads": dict(Counter(Counter(consumers.values()).values())),
        "flagged_vselect_outputs_with_later_reads": len(read_versions & consumers.keys()),
        "flags_in_winning_pointer_cone": len(route & flags),
        "flags_in_late_indirect_dispatch_cone": len(closure(parents, jump_roots, set()) & flags),
        "flags_remaining_after_existing_dispatch_is_free": len(no_late_dispatch & flags),
        "flags_remaining_after_all_r7_route_choices_are_free": len(live_with_free_route & flags),
        "mask_words_still_live_after_free_r7_route": len(mask & live_with_free_route),
        "mask_producer": donor.slots[next(iter(mask))[:3]],
        "flags_remaining_after_ptr_outputs_only_are_free": {
            label: len(closure(parents, roots, pointers) & flags) for label, roots in roots_after_pointer_cut.items()
        },
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("public_861", type=Path)
    args = parser.parse_args()
    print(json.dumps([audit(args.public_861, seed) for seed in (123, 9241)], indent=2, sort_keys=True))


if __name__ == "__main__":
    main()
