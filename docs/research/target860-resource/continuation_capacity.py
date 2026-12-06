"""Bound LOAD capacity with preserved hash paths and two proposed bank reloads per group."""

import argparse
import gzip
import json
from collections import Counter
from functools import lru_cache
from hashlib import sha256
from pathlib import Path

from scripts.public_hash_trace import C5
from scripts.research.constant_issue_repair import instruction_digest
from scripts.research.public_d5_d9_cone import trace

HERE = Path(__file__).resolve().parent
NATIVE = "4e516339101725ec6fa7b4a3c2cc04078d66dafed8fa561fd97e6b31813f612b"
PUBLIC = "e25422b9281428cbde21b50e12606a9d672e9c34ecf706ed186b18c98572b4d4"
NATIVE_GATHER_LOADS = 1536
NATIVE_TOTAL_LOADS = 1655
TERMINAL = {
    "a94ec06b76eaabdce3fb5d691364b2e8209a8b7eb6b929776ca4b943997a5e4c": ("r14-2group-all-select", 914, 1520),
    "b6637473b35d1e39245857e3be6516228bf2561aedee05ba6c444ac985c04f8f": ("r14-2group-max-fma", 930, 1520),
    "a4223195df3aa296ef76d9c937ec73d81e4c572b2a55085183427ff59e5d5d0a": ("r14-4group-max-fma", 929, 1504),
}
GATHER_ROUNDS = (3, 5, 7, 9, 10, 14)
LOADS_PER_TICK = 2
TARGET_CYCLES = 860


def read_tape(path):
    opener = gzip.open if path.suffix == ".gz" else open
    with opener(path, "rt") as stream:
        return json.load(stream)["instrs"]


def check_digest(program, expected):
    actual = instruction_digest(program)
    if actual != expected:
        raise ValueError(f"instruction digest {actual} differs from the pinned digest {expected}")


def read_trace(program, cycles, seed, header):
    ledger, details = {}, {}
    trace(program, cycles, seed, layout=header, capture=ledger, observe=lambda **result: details.update(result))
    return ledger, details


def operands(details, rnd, item):
    head = details["heads"][rnd, item]
    mixed = head
    observations = details["observations"]
    _, opcode, values, sources, _ = observations[mixed]
    while opcode in ("select", "vselect"):
        mixed = sources[1 if values[0] else 2]
        _, opcode, values, sources, _ = observations[mixed]
    assert opcode == "^"
    expected = details["reference"][rnd, item, "node_val"]
    (j,) = (k for k, value in enumerate(values) if value in (expected, expected ^ C5))
    return head, sources[j], sources[1 - j]


def origin_tracker(loads, obs):
    @lru_cache(None)
    def data_origins(token):
        """Follow payloads and the selected data arm, discarding address/condition ancestry."""
        if token is None:
            return frozenset()
        _, opcode, args, uses, _ = obs[token]
        if token in loads:
            stored = loads[token][4]
            return data_origins(stored) if stored else frozenset([token])
        if token[1] == "store":
            return data_origins(uses[1])
        if opcode in ("select", "vselect"):
            return data_origins(uses[1 if args[0] else 2])
        if opcode == "vbroadcast":
            return data_origins(uses[0])
        if opcode == "^":
            return data_origins(uses[0]) | data_origins(uses[1])
        return frozenset()

    return data_origins


def early_load_floor(tail_by_issue, axis):
    # With zero release times and all other engines free, issuing in order of
    # descending tail attains this lower bound for unit-sized LOAD issues.
    tails = sorted((pair[axis] for pair in tail_by_issue.values()), reverse=True)
    return max(
        ((count + LOADS_PER_TICK - 1) // LOADS_PER_TICK + tail, count, tail)
        for count, tail in enumerate(tails, start=1)
    )


def native(program, seed, header, *, expected_gathers=NATIVE_GATHER_LOADS):
    ledger, details = read_trace(program, len(program), seed, header)
    loads = ledger["load_address"]
    obs = details["observations"]
    memory = ledger["memory"]

    data_origins = origin_tracker(loads, obs)

    def longest_chain(start, end, *, selects=False):
        @lru_cache(None)
        def path(token):
            if token == start:
                return (start,)
            if token is None or token[0] <= start[0]:
                return ()
            _, opcode, args, inputs, _ = obs[token]
            if selects and opcode in ("select", "vselect"):
                inputs = (inputs[0], inputs[1 if args[0] else 2])
            elif token[1] not in ("alu", "valu"):
                return ()
            longest = max((path(parent) for parent in inputs), key=len, default=())
            return longest + (token,) if longest else ()

        result = path(end)
        assert result and all(a[0] < b[0] for a, b in zip(result, result[1:]))
        return result

    @lru_cache(None)
    def constant_sources(token):
        if token is None:
            return frozenset()
        if token in loads:
            return None
        if token[1] == "load":
            assert obs[token][1] == "const"
            return frozenset([token[:3]])
        if token[1] not in ("alu", "valu", "flow"):
            return None
        parents = [constant_sources(p) for p in obs[token][3]]
        return None if any(v is None for v in parents) else frozenset().union(*parents)

    gathers = {r: set() for r in GATHER_ROUNDS}
    tree, values = {}, set()
    drains = Counter()
    digest = sha256()
    job_tails = {}
    literal_tails = {}

    def charge(issues, key, pair):
        prior = issues.get(key, (0, 0))
        issues[key] = tuple(max(x, y) for x, y in zip(prior, pair, strict=True))

    for i in range(256):
        rounds = [operands(details, r, i) for r in range(16)]
        # Each round's node mix feeds the next mix's value operand through a
        # chain of retained arithmetic. Crossing rounds needs one more tick.
        chains = [longest_chain(rounds[r][0], rounds[r + 1][2]) for r in range(15)]
        store = ledger["memory_versions"][memory[6] + i]
        payload = ledger["stores"][store][1]
        last_hash = longest_chain(rounds[15][0], payload)
        terminal_select = longest_chain(rounds[14][0], rounds[15][0], selects=True)
        # From the supplying LOAD, one edge enters round 14. After the final
        # hash there is one edge into the output STORE.
        value_tail = 1 + len(chains[14]) + len(last_hash)
        # The selector path's edge count plus the entering LOAD edge is its
        # node count. The last hash's node count includes the final STORE edge.
        selector_tail = len(terminal_select) + len(last_hash)
        drains[value_tail, selector_tail] += 1
        digest.update(json.dumps([chains, terminal_select, last_hash, store], separators=(",", ":")).encode())
        # Multiple uses of one LOAD strengthen its deadline without adding another issue.
        before = [0] * 15
        for r in reversed(range(14)):
            before[r] = before[r + 1] + len(chains[r])

        def at(r):
            return (value_tail + before[r], selector_tail + before[r])

        for chain in chains[:14]:
            # These are surviving arithmetic operations on the hash value path.
            # Give their literal loads the same deadline as the R14 input,
            # granting all intervening latency for free.
            for operation in chain[1:]:
                for operand in obs[operation][3]:
                    for key in constant_sources(operand) or ():
                        charge(literal_tails, key, (value_tail, selector_tail))
        # The native tapes do not execute these proposed bank reloads. Charge
        # a distinct issue for each eight-lane group at R6 and again at R7.
        for r in (6, 7):
            charge(job_tails, ("bank", r, i // 8), at(r))
        for r, (_, node, value) in enumerate(rounds[:15]):
            if r in gathers and node in loads:
                assert loads[node][2] == "vload"
                gathers[r].add(node[:3])
                charge(job_tails, node[:3], at(r))
            if r == 0:
                (entry,) = (t for t in data_origins(value) if loads[t][0] == memory[6] + i)
                assert loads[entry][2] == "vload"
                values.add(entry[:3])
                charge(job_tails, entry[:3], at(0))
            offset = details["reference"][r, i, "idx"]
            if r <= 8 and offset < 511:
                (entry,) = (t for t in data_origins(node) if loads[t][0] == memory[4] + offset)
                assert loads[entry][2] == "vload"
                # A single witnessed use is enough to fix a supplier's deadline.
                tree[entry[:3]] = min(r, tree.get(entry[:3], r))
                charge(job_tails, entry[:3], at(r))

    assert all(len(gathers[r]) == 256 for r in GATHER_ROUNDS if r != 14)
    assert sum(map(len, gathers.values())) == expected_gathers
    source_loads = set.union(*gathers.values(), values, set(tree))
    assert len(source_loads) == sum(map(len, gathers.values())) + len(values) + len(tree)
    assert len(job_tails) == len(source_loads) + 64
    assert len(tree) == 64 and len(values) == 32
    assert len(literal_tails) == 4 and job_tails.keys().isdisjoint(literal_tails)
    retired_gathers = NATIVE_GATHER_LOADS - expected_gathers
    assert sum(issue[1] == "load" for issue in ledger["slots"]) == NATIVE_TOTAL_LOADS - retired_gathers
    assert drains == {(19, 21): 256}
    counts = dict(gathers=sum(map(len, gathers.values())), tree=len(tree), values=len(values))
    result = {}
    for axis, name in enumerate(("value_chain", "original_terminal_selector")):
        floor, n, tail = early_load_floor(job_tails, axis)
        avail = LOADS_PER_TICK * (TARGET_CYCLES - tail)
        result[name] = dict(tail=tail, window_floor=floor, load_cohort=n, slots_at_860=avail, excess=n - avail)
        if n == len(job_tails):
            result[name]["max_two_reload_groups"] = min(32, (avail - len(source_loads)) // 2)
        result[name]["with_hash_literal_loads"] = early_load_floor(job_tails | literal_tails, axis)[0]
    return dict(
        hash_literal_loads=len(literal_tails),
        header=header,
        seed=seed,
        source=counts,
        first_tree_uses=dict(sorted(Counter(tree.values()).items())),
        hash_paths_sha256=digest.hexdigest(),
        terminal_lags={str(pair): n for pair, n in sorted(drains.items())},
        bounds=result,
    )


def bank_issue(token, ledger):
    address, _, opcode, _, writer, _ = ledger["load_address"][token]
    assert opcode == "vload" and writer in ledger["stores"]
    assert writer[0] < token[0] and ledger["stores"][writer][0] == address
    return token[:3]


def public(program, seed):
    ledger, details = read_trace(program, 861, seed, 7)
    rows = {}
    for r in GATHER_ROUNDS:
        loads, stored = set(), []
        for i in range(256):
            _, producer, _ = operands(details, r, i)
            if producer in ledger["load_address"]:
                loads.add(producer[:3])
            else:
                stored.append(i)
        rows[r] = dict(loads=len(loads), other_inputs=stored)
    assert rows[14]["other_inputs"] == list(range(224, 256))
    origins = origin_tracker(ledger["load_address"], details["observations"])
    mem, loads = ledger["memory"], ledger["load_address"]
    cohorts = {k: set() for k in ("queries", "tree", "values", "child_bank", "cursor_bank")}
    rounds = sorted(set(GATHER_ROUNDS).union(range(9)))
    for i in range(256):
        for r in rounds:
            _, node, val = operands(details, r, i)
            if r in GATHER_ROUNDS and node in loads:
                cohorts["queries"].add(node[:3])
            if r == 6:
                cohorts["child_bank"].add(bank_issue(node, ledger))
            if r == 7:
                cohorts["cursor_bank"].add(bank_issue(loads[node][1], ledger))
            if r == 0:
                (source,) = (t for t in origins(val) if loads[t][0] == mem[6] + i)
                cohorts["values"].add(source[:3])
            if r <= 8:
                address = mem[4] + details["reference"][r, i, "idx"]
                (source,) = (t for t in origins(node) if loads[t][0] == address)
                cohorts["tree"].add(source[:3])
    used = set.union(*cohorts.values())
    assert len(used) == sum(map(len, cohorts.values()))
    others = Counter(slot[0] for key, slot in ledger["slots"].items() if key[1] == "load" and key not in used)
    counts = {k: len(v) for k, v in cohorts.items()}
    assert counts == dict(queries=1504, tree=65, values=32, child_bank=32, cursor_bank=32)
    assert others == {"const": 1, "vload": 18}
    return dict(seed=seed, rounds=rows, load_issues=counts, remaining=dict(others))


def native_traces(program, expected_gathers=NATIVE_GATHER_LOADS):
    return [
        native(program, seed, header, expected_gathers=expected_gathers) for header in (7, 8) for seed in (123, 9241)
    ]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--public", type=Path, help="original frozen 861 archive for the donor comparison")
    parser.add_argument(
        "--terminal", type=Path, action="append", help="pinned #827 tape (.json or .json.gz), repeatable"
    )
    args = parser.parse_args()
    program = read_tape(HERE / "native.kernel.json.gz")
    check_digest(program, NATIVE)
    report = dict(native_sha256=NATIVE, native=native_traces(program))
    if args.public:
        donor = read_tape(args.public)
        check_digest(donor, PUBLIC)
        report.update(public_sha256=PUBLIC, public=[public(donor, seed) for seed in (123, 9241)])
    if args.terminal:
        report["terminal"] = []
        for path in args.terminal:
            tape = read_tape(path)
            digest = instruction_digest(tape)
            if digest not in TERMINAL:
                parser.error(f"{path}: instruction digest {digest} is not a pinned #827 tape")
            name, cycles, expected_gathers = TERMINAL[digest]
            assert len(tape) == cycles
            report["terminal"].append(
                dict(name=name, sha256=digest, cycles=cycles, native=native_traces(tape, expected_gathers))
            )
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
