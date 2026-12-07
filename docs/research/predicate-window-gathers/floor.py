"""Bound every subset of early-load choices by granting their results at entry."""

from collections import Counter, defaultdict
import gzip
import json

from anchor_relaxation import scaled_bit
from experiment import SOURCE
from scripts.research.scratch_order_cut import tape_key
from semantic_floor import account, lift
from sites import memory_facts, word_versions


def run(tape):
    terms, stores, addresses = lift(tape)
    ops, definitions, readers, _ = word_versions(tape)
    recognized = {s.load for s in memory_facts(tape, ops, definitions, readers, 7)[0]}
    recognized &= {s.load for s in memory_facts(tape, ops, definitions, readers, 8)[0]}
    # Use physical operation IDs solely to match the two decoders of this tape.
    results = {}
    pointers = set()

    for (op, operands, origin), node in terms.index.items():
        if op != "load" or not scaled_bit(terms, operands[0], -4):
            continue
        index, lane = origin
        if ops[index].slot[0] != "vload":
            raise ValueError("unexpected consumer of scaled pointer")
        results.setdefault(index, {})[lane] = node
        pointers.add(operands[0])

    if not recognized <= results.keys():
        raise ValueError("finite-domain and normalized recognizers disagree")

    def evaluate(sites, other=()):
        granted = {n for i in sites for n in results[i].values()}
        granted.update(other)
        report = account(terms, stores, addresses, 860, live_ins=granted)
        return {
            "granted_gathers": len(sites),
            "granted_result_or_address_words": len(granted),
            "lower_bound": report["lower_bound"],
            "terms": report["terms"],
            "window": report["strongest_windows"]["arithmetic"],
            "target_deficit": report["target_deficit"],
        }

    other_users = Counter()
    for index in results:
        word = ops[index].reads[0]
        names = sorted(ops[i].slot[0] for i in readers[word, definitions[index][0]] if i != index)
        other_users[",".join(names)] += 1
    uses = defaultdict(set)
    for node, (_, args) in enumerate(terms.nodes):
        for operand in args:
            uses[operand].add(node)
    later = {u for p in pointers for u in uses[p] if terms.nodes[u][0] == "+"}
    terminal = {u for p in later for u in uses[p] if terms.nodes[u][0] == "multiply_add"}
    consumers = Counter(terms.nodes[u][0] for p in terminal for u in uses[p])
    return {
        "source_sha256": tape_key(tape),
        "remaining_address_users": dict(other_users),
        "downstream_address_adds": len(later),
        "downstream_address_fmas": len(terminal),
        "terminal_fma_consumers": dict(consumers),
        "original": evaluate(()),
        "all_eligible_results_free": evaluate(recognized),
        "all_scaled_pointer_results_free": evaluate(results),
        "sensitivity_only": {
            "downstream_add_results_free": evaluate((), later),
            "gathers_and_downstream_add_results_free": evaluate(results, later),
            "terminal_fma_results_free": evaluate((), terminal),
        },
    }


if __name__ == "__main__":
    print(json.dumps(run(json.loads(gzip.decompress(SOURCE.read_bytes()))), indent=2, sort_keys=True))
