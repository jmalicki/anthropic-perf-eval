import argparse, json, random, collections
from pathlib import Path
import problem
from upstream.tests import frozen_problem as frozen

K = 0xB55A4F09


# Identify R4 half-demanded selects dynamically from their actually selected node words.
def sample(code, model, seed, known=None, signature=None, bit=0):
    random.seed(seed)
    tree = model.Tree.generate(10)
    inp = model.Input.generate(tree, 256, 16)
    mem = model.build_mem_image(tree, inp)
    idx = inp.indices[:]
    v = inp.values[:]
    for _ in range(4):
        for j in range(256):
            v[j] = model.myhash(v[j] ^ tree.values[idx[j]])
            idx[j] = 2 * idx[j] + 1 + (v[j] % 2)
    expected = {
        (g, k): tuple(tree.values[idx[g * 8 + j]] ^ K for j in range(k, 8, 2)) for g in range(32) for k in range(2)
    }
    matches = collections.defaultdict(list)
    pred = {}
    tick = -1

    class M(model.Machine):
        def step(self, bundle, core):
            nonlocal tick
            tick += 1
            for s in bundle.get("flow", []):
                if s[0] != "vselect" or abs(s[3] - s[4]) != 1:
                    continue
                if known is None:
                    for offset in (0, 1):
                        active = tuple(
                            core.scratch[(s[3] if core.scratch[s[2] + j] else s[4]) + j] for j in range(offset, 8, 2)
                        )
                        for site, values in expected.items():
                            if active == values:
                                matches[site].append((tick, offset))
                elif tick in known:
                    g, k, offset = known[tick]
                    act = tuple(
                        core.scratch[(s[3] if core.scratch[s[2] + j] else s[4]) + j] for j in range(offset, 8, 2)
                    )
                    assert act == expected[g, k]
                    for j, val in enumerate(core.scratch):
                        if val:
                            signature[tick][j] |= 1 << bit
                    pred[tick] = s[2]
            return super().step(bundle, core)

    m = M(mem, code, model.DebugInfo(scratch_map={}), n_cores=1)
    m.enable_pause = False
    m.enable_debug = False
    m.run()
    return matches, pred


def screen(code):
    first, _ = sample(code, frozen, 123)
    second, _ = sample(code, frozen, 9241)
    known = {}
    for site in first:
        common = set(first[site]) & set(second[site])
        assert len(common) == 1, (site, common)
        tick, offset = common.pop()
        known[tick] = (*site, offset)
    assert len(known) == 64, len(known)
    sg = {t: [0] * 1536 for t in known}
    bit = 0
    for model in (frozen, problem):
        for seed in range(16):
            _, pred = sample(code, model, seed, known, sg, bit)
            bit += 1
    savings = []
    full = []
    for tick, (group, parity, offset) in sorted(known.items()):
        row = sg[tick]
        demand = collections.Counter({row[pred[tick] + j]: 2 for j in range(offset, 8, 2)})
        assert len(demand) == 4
        scores = [sum((collections.Counter(row[base : base + 8]) & demand).values()) for base in range(1529)]
        maximum = max(scores)
        savings.append(maximum)
        if maximum == 8:
            full.append((tick, group, parity))
    print(
        "sites",
        len(known),
        "max preexisting matching zero/nonzero lanes in any permutation",
        dict(collections.Counter(savings)),
        "minimum additional word definitions",
        sum(8 - s for s in savings),
        "full direct banks",
        full,
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Find physical R4 predicate banks on the full 881-cycle tape")
    parser.add_argument("tape", type=Path)
    screen(json.loads(parser.parse_args().tape.read_text())["instrs"])
