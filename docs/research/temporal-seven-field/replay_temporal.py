"""Reconstruct protected tree words from live packet fields and verify the native tape."""

from collections import defaultdict
from hashlib import sha256
from pathlib import Path
import gzip
import json

import frame
import problem
from compact import schedule
from replay import run, wire
from scripts.research.scratch_version_layout import verify_versions
from upstream.tests import frozen_problem


def locations(n, code, h):
    answer = {}

    def visit(tick, bundle, scratch, mem):
        for j, sl in enumerate(bundle.get("store", ())):
            if sl[0] != "vstore":
                continue
            ptr = scratch[sl[1]].const
            if ptr is None or not 7 <= ptr - h < 511:
                continue
            base = ptr - h
            if any(x.origin != ptr + i or x.mask for i, x in enumerate(scratch[sl[2] : sl[2] + 8])):
                continue
            choices = defaultdict(list)
            for addr, w in enumerate(mem):
                if w.origin is None or not 0 <= w.origin - ptr < 8 or w.mask not in (0, 3042594569):
                    continue
                # Use the staged tree and input slab, including already-restored source words.
                region = "tree" if h <= addr < h + 511 else "slab" if h + 2047 <= addr < h + 2047 + 512 else None
                if region is None:
                    continue
                lo = h if region == "tree" else h + 2047
                off = addr - lo
                pack = (off // 8) * 8 if region == "slab" else 7 + 8 * ((off - 7) // 8)
                if pack < 0 or ptr <= addr < ptr + 8 and w.mask == 0:
                    continue
                choices[w.origin - ptr].append((region, pack, off - pack, w.mask))
            if len(choices) == 8:
                # Cover distinct original words with full VLOADs. Prefer exact/unmasked when tied.
                chosen = {}
                missing = set(range(8))
                while missing:
                    bypack = defaultdict(set)
                    for lane in missing:
                        for reg, offset, _, _ in choices[lane]:
                            bypack[reg, offset].add(lane)
                    pack, covered = min(bypack.items(), key=lambda item: (-len(item[1]), item[0]))
                    for lane in covered:
                        chosen[lane] = min((entry for entry in choices[lane] if entry[:2] == pack), key=lambda e: e[-1])
                    missing -= covered
                answer[tick, j, base] = [chosen[i] for i in range(8)]

    frame.prove(code, h, before_effect=visit, scratch_words=n)
    return answer


def reroute(n, code, spans):
    result = []
    ptrs = {}
    nextword = n
    tree, slab, msk, zero = range(n, n + 4)
    nextword += 4
    result += [
        {"load": [["const", tree, 4], ["const", slab, 5]]},
        {"load": [["load", tree, tree], ["load", slab, slab]]},
        {"load": [["const", msk, 3042594569]]},
    ]
    bytime = defaultdict(list)
    for (tick, index, off), lanes in spans.items():
        bytime[tick].append((index, lanes))
    for tick, b in enumerate(code):
        row = {e: [sl.copy() for sl in slots] for e, slots in b.items()}
        for index, lanes in bytime[tick]:
            packs = {}
            for reg, off, _, _ in lanes:
                if (reg, off) in packs:
                    continue
                key = reg, off
                if key not in ptrs:
                    ptrs[key] = nextword
                    nextword += 1
                    result.append({"flow": [["add_imm", ptrs[key], tree if reg == "tree" else slab, off]]})
                packs[key] = nextword
                nextword += 8
                result.append({"load": [["vload", packs[key], ptrs[key]]]})
            dest = nextword
            nextword += 8
            result.append(
                {
                    "alu": [
                        ["^", dest + i, packs[reg, off] + lane, msk if mask else zero]
                        for i, (reg, off, lane, mask) in enumerate(lanes)
                    ]
                }
            )
            row["store"][index][2] = dest
        result.append(row)
    return nextword, result


def archive(name, digest):
    raw = gzip.decompress(Path(__file__).with_name(name).read_bytes())
    if sha256(raw).hexdigest() != digest:
        raise ValueError(f"unexpected fixture {name}")
    return json.loads(raw)


def main():
    n, code = archive("logical.json.gz", "596db0bda422ece01f24a57fb5c2928cf9948ad5d4d64090ce145deb30531cf7")
    candidates = locations(n, code, 7)
    if candidates != locations(n, code, 8) or len(candidates) != 36:
        raise ValueError("restoration cohorts differ across memory layouts")

    def priority(item):
        location, lanes = item
        return len({field[:2] for field in lanes}), location[2]

    selected = dict(sorted(candidates.items(), key=priority)[:22])
    n, restored = reroute(n, code, selected)
    physical = archive("allocation.json.gz", "5644d29bb0ee738494ead6248c22443849f01c2b1cc35ec278c198a978d16c81")
    checked = verify_versions(restored, physical, n, 1536)
    lowered = schedule(physical)
    digest = sha256(wire(lowered)).hexdigest()
    if digest != "0587d390c78b6a6ec47764d294afe09dfc15870bf686f0edaced8a8f29a94d16":
        raise ValueError("compacted tape digest")
    print(
        json.dumps(
            {
                "restored_offsets": [k[2] for k in selected],
                "checked_scratch_read_lanes": checked,
                "sha256": digest,
                "issues": {e: sum(len(b.get(e, ())) for b in lowered) for e in problem.SLOT_LIMITS},
                "frames": [frame.prove(lowered, h) for h in (7, 8)],
                "machines": [run(m, lowered, s) for m in (problem, frozen_problem) for s in (1, 67, 123, 9241)],
            },
            sort_keys=True,
        )
    )


if __name__ == "__main__":
    main()
