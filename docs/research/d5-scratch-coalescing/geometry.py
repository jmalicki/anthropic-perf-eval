"""Count potential coalescing credit across all common field orders and load orders."""

from functools import cache
from itertools import combinations
import json


def partitions(views):
    if not views:
        yield ()
        return
    head, *rest = views
    for partition in partitions(rest):
        yield ((head,), *partition)
        for i in range(len(partition)):
            yield (*partition[:i], (head, *partition[i]), *partition[i + 1 :])


def lanes(width, mask):
    return [i for i in range(width) if mask >> i & 1]


@cache
def minimum_clobbers(width, even, odd, mask):
    """Minimize a lower bound on clobbers over all strict load orders."""
    if not mask:
        return 0
    present = lanes(width, mask)
    losses = []
    for earliest in present:
        later = [j for j in present if j != earliest]
        if not later:
            survivors = width
        elif min(later) < earliest < max(later):
            # The two writer windows together cover the entire earlier packet.
            survivors = 0
        else:
            survivors = min(abs(j - earliest) for j in later)
        wanted = odd if earliest % 2 else even
        losses.append(max(0, wanted - survivors) + minimum_clobbers(width, even, odd, mask ^ (1 << earliest)))
    return min(losses)


@cache
def cluster_credits(width, even, odd, temporary_hops):
    """Credit a zero-move word by one, and charge an away-and-back word by one."""
    result = [(0, 0)]
    for mask in range(1, 1 << width):
        present = lanes(width, mask)
        wanted = {i: odd if i % 2 else even for i in present}
        if not all(wanted.values()):
            continue
        credit = sum(wanted.values())
        if temporary_hops:
            credit -= 2 * minimum_clobbers(width, even, odd, mask)
        elif any(min(wanted[i], wanted[j]) > j - i for i, j in combinations(present, 2)):
            continue
        result.append((mask, credit))
    return result


def audit(width, pointers, full, temporary_hops):
    """Relax different clusters to independent scratch while retaining common field views."""
    views = [2] * pointers + ([2] * 2 if full else [0, 0, 1, 1])
    signatures = set()
    for partition in partitions(tuple(range(len(views)))):
        signatures.add(
            tuple(sorted((sum(views[i] != 1 for i in group), sum(views[i] != 0 for i in group)) for group in partition))
        )
    best = 0
    witness = None
    for partition in sorted(signatures):
        allocations = {0: 0}
        for even, odd in partition:
            old, allocations = allocations, {}
            for used, score in old.items():
                for new, credit in cluster_credits(width, even, odd, temporary_hops):
                    if used & new == 0:
                        key = used | new
                        allocations[key] = max(allocations.get(key, 0), score + credit)
        score = max(allocations.values())
        if score > best:
            best, witness = score, partition
    return {
        "width": width,
        "pointer_fields": pointers,
        "full_select": full,
        "arbitrary_scalar_hops": temporary_hops,
        "partition_signatures": len(signatures),
        "max_net_copy_credit": best,
        "best_relaxed_signature": witness,
        "copy_lower_bound": width * (pointers + 2) - best,
    }


if __name__ == "__main__":
    cases = [(4, 1, False), (8, 1, False), (8, 4, False), (8, 1, True)]
    print(json.dumps([audit(*case, hops) for case in cases for hops in (False, True)], indent=2))
