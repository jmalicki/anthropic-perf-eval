"""Compare exact field-by-field D5 and D7 suppliers in a translated physical tape."""

from collections import Counter, defaultdict


def check(base, source, changed, dates, shared_profiles, translations, *, prove_changed=None):
    # The external-R7 control explicitly replaces the D5 anchor consumers.
    observed = ("d7", "d9") if prove_changed is not None else ("d5", "d7", "d9")
    if prove_changed is None:
        prove_changed = base.prove
    graph = base.graph
    deps, _, _ = base.merge_profiles(shared_profiles)
    stores = {s for (load, lane), links in deps.items() if load in base.bank for s, _ in links}
    d5 = set()
    for store in stores:
        op, a, w = graph.slots[store]
        ref = graph.source(w, store[0])
        assert op == "store" and graph.slots[ref][0] == "vload" and w - graph.slots[ref][1] in (3, 4)
        d5.add(ref)
    groups = base.source_sites(source)
    d7 = {ref for _, loads, _ in groups.values() for ref in loads}
    d9 = set()
    for _, _, observer in groups.values():
        d9.update(u for u in graph.uses[observer] if graph.slots[u][0] == "vload")
    assert len(d5) == len(d7) == len(d9) == 256
    protected = []

    def exact(a, b):
        return (a.origin is not None and a.origin == b.origin and a.mask == b.mask) or (
            a.const is not None and a.const == b.const
        )

    for h, _ in shared_profiles:
        delta = translations[h]
        by_date = defaultdict(list)
        for kind, items in (("d5", d5), ("d7", d7), ("d9", d9)):
            if kind not in observed:
                continue
            for ref in items:
                by_date[ref[0]].append((kind, ref))
        original = {}

        def collect(t, scratch, memory):
            for kind, ref in by_date[t]:
                port = graph.slots[ref][2]
                possible = scratch[port].values
                assert possible
                wanted = range(5) if kind == "d5" else range(5, 8) if kind == "d7" else (7,)
                original[ref] = {a: [memory[a + i] for i in wanted] for a in possible}

        base.prove(source, h, observe=collect)
        actual_dates = {dates[t]: items for t, items in by_date.items() if items}
        counts = Counter()
        identities = defaultdict(set)
        precise = Counter()

        def compare(t, scratch, memory):
            for kind, ref in actual_dates.get(t, ()):
                port = graph.slots[ref][2]
                shift = delta if kind == "d7" else 0
                exp = original[ref]
                got = scratch[port].values
                assert got == {a + shift for a in exp}, (
                    h,
                    t,
                    kind,
                    len(got),
                    len(exp),
                    sorted(got)[:3],
                    sorted(exp)[:3],
                )
                for a, fields in exp.items():
                    b = a + shift
                    counts[kind] += 1
                    identities[kind].add(a)
                    if kind == "d5":
                        assert all(exact(v, memory[b + i]) for i, v in enumerate(fields[:3])), (h, t, kind, a, fields)
                        for i in (3, 4):
                            assert fields[i].const is not None and memory[b + i].const == fields[i].const + delta
                        precise[kind] += 5
                    elif kind == "d7":
                        assert all(exact(v, memory[b + i]) for i, v in zip(range(5, 8), fields)), (
                            h,
                            t,
                            kind,
                            a,
                            fields,
                        )
                        precise[kind] += 3
                    else:
                        assert exact(fields[0], memory[b + 7]), (h, t, kind, a, fields)
                        precise[kind] += 1

        proof = prove_changed(changed, h, observe=compare)
        protected.append(
            dict(
                header=h,
                translation=delta,
                finite_address_cases=dict(counts),
                precise_words=dict(precise),
                distinct_addresses={k: len(v) for k, v in identities.items()},
                frame=proof,
            )
        )
    return protected
