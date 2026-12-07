"""Identify reusable roles without treating every load from Tree as a bank read."""

from geometry import s
from release import d3_reads, releases


def original_roles():
    data, _, _ = s.base.merge_profiles(s.profiles)
    loads = set(s.base.bank)
    stores = {r for (ref, _), links in data.items() if ref in loads for r, _ in links}
    d5 = {s.base.graph.source(s.base.graph.slots[r][2], r[0]) for r in stores}
    d3 = d3_reads(7)
    drops = releases()
    restores = drops["d3_d5_and_r7_bank"] - drops["d3_d5"]
    return d3, d5, loads, stores, restores
