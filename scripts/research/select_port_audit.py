"""Audit the physical input ports of native packet-child and palette selects."""

import argparse
import gzip
import json
from collections import Counter, defaultdict
from pathlib import Path

from scripts.research.native_d3_tree_compact import (
    KERNEL_SHA,
    SSA_SHA,
    Calendar,
    Schedule,
    observable_words,
    read_pinned,
)

if not __debug__:
    raise RuntimeError("The select port audit requires assertions to be enabled")


def source_roles(archive):
    schedule = Schedule(read_pinned(archive / "native.ssa.json", SSA_SHA))
    result = {}
    for index, slot in enumerate(schedule.lowered):
        if slot["engine"] != "flow" or slot["opcode"] != "vselect":
            continue
        sid, _ = schedule.owner[index]
        info = schedule.ssa[sid]["source_info"]
        if info["round"] in (7, 8, 9):
            result[slot["cycle"]] = (
                f"R{info['round']}-{info['phase']}",
                info["group"],
                sid,
            )
    return result


def project(archive, native_roles):
    """Track original bundle identities until the existing physical builder repacks."""
    import full
    import joint_d9
    import stream

    from scripts.research import native_d5_one_anchor

    state = {}
    old_stream, old_r9 = stream.stream, full.r9

    def remember_stream(staged, *args, **kwargs):
        state["epochs"] = {id(bundle): tick for tick, bundle in enumerate(staged)}
        return old_stream(staged, *args, **kwargs)

    def remember_r9(*args, **kwargs):
        state["groups"] = old_r9(*args, **kwargs)
        return state["groups"]

    def before_repacking(tape, extra):
        state["code"], state["extra"] = tape, extra
        return None, None

    stream.stream, full.r9 = remember_stream, remember_r9
    try:
        full.build(
            archive,
            layout=before_repacking,
            aligned=True,
            stream_anchor=True,
            slim=native_d5_one_anchor,
        )
    finally:
        stream.stream, full.r9 = old_stream, old_r9

    code, extra, epochs = state["code"], state["extra"], state["epochs"]
    source_limit = extra.next
    selected = {
        t: native_roles[epochs[id(bundle)]]
        for t, bundle in enumerate(code)
        if id(bundle) in epochs
        and epochs[id(bundle)] in native_roles
        and bundle.get("flow")
        and bundle["flow"][0][0] == "vselect"
    }

    # The joint builder inserts two selects around the original R9 sites.
    # Enumerate their source order, including two inserts sharing one bundle.
    positions = {
        id(slot): (t, engine)
        for t, bundle in enumerate(code)
        for engine, slots in bundle.items()
        for slot in slots
    }
    additions, removals = defaultdict(list), Counter()
    for group, (high, middle, low) in enumerate(state["groups"]):
        additions[positions[id(high)][0]].append(("R9-new-high", group, None))
        additions[positions[id(low)][0]].append(("R9-new-low", group, None))
        removals[positions[id(middle)]] += 1
    joint = joint_d9.rewrite(code, extra, state["groups"])
    projected = {}
    tick = 2
    for t, bundle in enumerate(code):
        for tag in additions[t]:
            assert joint[tick]["flow"][0][0] == "vselect"
            projected[tick] = tag
            tick += 1
        live_slots = {
            engine: len(slots) - removals[t, engine] for engine, slots in bundle.items()
        }
        if any(live_slots.values()):
            assert {
                engine: len(slots) for engine, slots in joint[tick].items()
            } == live_slots
            if t in selected:
                projected[tick] = selected[t]
            tick += 1
    assert tick == len(joint)
    return (code, selected, source_limit), (joint, projected, extra.next)


def version_pressure(calendar, births):
    starts_and_ends = [0] * (2 * len(calendar.rows) + 2)
    initial_last_read = {}
    for bundle in calendar.rows:
        for site, _, _, reads, _, _ in bundle:
            for start, versions in reads:
                for lane, version in enumerate(versions):
                    if version == 0:
                        initial_last_read[start + lane] = 2 * site[0]
    for last in initial_last_read.values():
        starts_and_ends[0] += 1
        starts_and_ends[last + 1] -= 1
    for version, site in births.items():
        first = 2 * site[0] + 1
        last = max(
            (2 * reader[0] for reader, _ in calendar.uses[version]), default=first
        )
        starts_and_ends[first] += 1
        starts_and_ends[last + 1] -= 1
    count = 0
    pressure = []
    for change in starts_and_ends:
        count += change
        pressure.append(count)
    return pressure


def census(code, tags):
    calendar = Calendar(code)
    live, births = observable_words(calendar)
    pressure = version_pressure(calendar, births)
    masks = defaultdict(Counter)
    groups = defaultdict(list)
    pairs, holes, occupied = Counter(), Counter(), Counter()
    for tick, (role, g, sid) in sorted(tags.items()):
        [slot] = code[tick]["flow"]
        assert slot[0] == "vselect"
        key = tick, "flow", tuple(slot)
        writes, operands = calendar.effects[key]
        mask = tuple(lane for lane, version in enumerate(writes) if version in live)
        masks[role]["".join(map(str, mask))] += 1
        groups[g].append((role, tick, sid, slot, writes, operands, mask))
        if role.startswith("R8"):
            left, right = operands[1][0], operands[2][0]
            required = {addr + lane for addr in (left, right) for lane in mask}
            blocked = [
                sum(addr + lane in required for addr in (left, right))
                for lane in range(8)
                if lane not in mask
            ]
            pairs[right - left] += 1
            holes[sum(bool(count) for count in blocked)] += 1
            occupied[sum(blocked)] += 1
    pressure_at_select = []
    share, overlap = Counter(), 0
    distinct = set()
    for records in groups.values():
        halves = [r for r in records if r[0].startswith("R8")]
        if not halves:
            continue
        early, late = halves
        for half in halves:
            pressure_at_select.append(pressure[2 * half[1]])
        predicate = early[5][0][1]
        assert late[5][0][1] == predicate
        distinct.add(predicate)
        for role, _, _, _, _, operands, _ in records:
            if role in ("R9-tree_access", "R9-new-high"):
                share[role] += operands[0][1] == predicate
        readers = [
            reader[0]
            for lane in early[6]
            for reader, _ in calendar.uses[early[4][lane]]
        ]
        overlap += max(readers) > late[1]
    return {
        "masks": dict(masks),
        "r8_arm_separation": pairs,
        "r8_blocked_outputs": holes,
        "r8_blocked_arm_words": occupied,
        "shared_r9_high_predicates": share,
        "r8_distinct_predicates": len(distinct),
        "r8_groups_with_output_overlap": overlap,
        "peak_distinct_word_versions": max(pressure),
        "r8_read_pressure": [min(pressure_at_select), max(pressure_at_select)],
    }


def main():
    from scratch_repack import verify

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive", type=Path)
    parser.add_argument("slim", type=Path)
    parser.add_argument("joint", type=Path)
    args = parser.parse_args()
    roles = source_roles(args.archive)
    native = read_pinned(args.archive / "native.kernel.json", KERNEL_SHA)["instrs"]
    result = {}
    datasets = (
        ("native", native, (native, roles, 1536)),
        *(
            (name, json.loads(gzip.decompress(path.read_bytes())), plan)
            for name, path, plan in zip(
                ("slim", "joint"),
                (args.slim, args.joint),
                project(args.archive, roles),
                strict=True,
            )
        ),
    )
    for name, code, (source, tags, limit) in datasets:
        result[name] = {
            "certificate": verify(source, code, source_words=limit),
            **census(code, tags),
        }
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
