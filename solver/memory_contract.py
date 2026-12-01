"""Memory contract: which input memory a kernel may leave overwritten (docs/EXECUTION_CONTRACT.md).

The upstream harness compares only the output values. Native kernels also keep the rest of the
problem's input memory intact (the "strong frame"); some techniques (records over the tree, a header
spill word, constant tables in memory) do not. This module makes that permission explicit, per
region, so a technique that overwrites input is used only under a contract that allows it, and a
validated kernel reports which regions it actually changed.

Regions (resolved from the entry image's own header, so the same names cover the 7-word frozen
layout and the local 8-word layout):

    header      words [0, forest_values_p)
    tree        n_nodes words at forest_values_p
    indices     batch_size words at inp_indices_p
    values      batch_size words at inp_values_p      (the output; always writable)
    extra_room  every word after the values

Each region except ``values`` is ``preserved`` or ``may-overwrite``. Preserved means the final
memory of the region equals the entry memory: a kernel may store into it (a borrow) provided the
entry value is back by the end, on every path. Under ``--full-output`` the index array is an output
and is compared with the reference whatever its field says.

API for transforms and research variants: ``MemoryContract.parse(spec).may_write(region)`` and
``require_write(region, what=...)``, which raises ``ContractViolation`` naming the region and the
contract.
"""
from __future__ import annotations

import random
from dataclasses import dataclass, field

PRESERVED = "preserved"
MAY_OVERWRITE = "may-overwrite"
MODES = (PRESERVED, MAY_OVERWRITE)

REGIONS = ("header", "tree", "indices", "values", "extra_room")
"""Every region of the memory image, in address order."""
CONFIGURABLE = ("header", "tree", "indices", "extra_room")
"""Regions whose mode the contract sets; ``values`` is the output."""

LAYOUTS = ("frozen7", "local8")
"""Header layouts: the upstream frozen image (7 words) and this repository's problem.py (8 words)."""

PRESETS = {
    # What native kernels rely on: header and tree intact (a restored borrow, such as the tree
    # packet lease, is allowed); the index array is unobserved under values-only and the extra
    # room is the problem's workspace.
    "frame-preserving": {"header": PRESERVED, "tree": PRESERVED, "indices": MAY_OVERWRITE,
                         "extra_room": MAY_OVERWRITE},
    # Exactly what the upstream harness observes: the output values. Everything else may change.
    "graded": {"header": MAY_OVERWRITE, "tree": MAY_OVERWRITE, "indices": MAY_OVERWRITE,
               "extra_room": MAY_OVERWRITE},
}
DEFAULT_PRESET = "frame-preserving"


class ContractViolation(ValueError):
    """A write, or a final memory, that the memory contract does not allow."""


@dataclass(frozen=True)
class MemoryContract:
    header: str = PRESERVED
    tree: str = PRESERVED
    indices: str = MAY_OVERWRITE
    extra_room: str = MAY_OVERWRITE
    layouts: tuple = LAYOUTS

    def __post_init__(self):
        for region in CONFIGURABLE:
            if getattr(self, region) not in MODES:
                raise ValueError(f"memory contract: {region}={getattr(self, region)!r}; expected one of {MODES}")
        if not self.layouts or any(lay not in LAYOUTS for lay in self.layouts):
            raise ValueError(f"memory contract: layouts {self.layouts!r}; expected a subset of {LAYOUTS}")

    # ---- construction -------------------------------------------------------------------
    @classmethod
    def preset(cls, name: str) -> "MemoryContract":
        if name not in PRESETS:
            raise ValueError(f"unknown memory contract preset {name!r}; expected one of {sorted(PRESETS)}")
        return cls(**PRESETS[name])

    @classmethod
    def parse(cls, spec=None) -> "MemoryContract":
        """None (legacy: frame-preserving), a MemoryContract, the dict of ``to_json``, or a string
        ``PRESET[,REGION=MODE...][,layouts=both|frozen7|local8]``."""
        if spec is None:
            return cls.preset(DEFAULT_PRESET)
        if isinstance(spec, MemoryContract):
            return spec
        if isinstance(spec, dict):
            base = cls.preset(spec.get("preset", DEFAULT_PRESET)) if spec.get("preset") in PRESETS else cls.preset(DEFAULT_PRESET)
            regions = {**{r: getattr(base, r) for r in CONFIGURABLE}, **(spec.get("regions") or {})}
            unknown = set(regions) - set(CONFIGURABLE)
            if unknown:
                raise ValueError(f"memory contract: unknown regions {sorted(unknown)}")
            return cls(**regions, layouts=tuple(spec.get("layouts") or base.layouts))
        tokens = [t.strip() for t in str(spec).split(",") if t.strip()]
        if not tokens:
            return cls.preset(DEFAULT_PRESET)
        base = tokens[0] if "=" not in tokens[0] else DEFAULT_PRESET
        rest = tokens[1:] if "=" not in tokens[0] else tokens
        values = {r: getattr(cls.preset(base), r) for r in CONFIGURABLE}
        layouts = LAYOUTS
        for token in rest:
            key, _, value = token.partition("=")
            if key == "layouts":
                layouts = LAYOUTS if value == "both" else (value,)
            elif key in CONFIGURABLE:
                values[key] = value
            elif key == "values":
                raise ValueError("memory contract: values is the output region and is always writable")
            else:
                raise ValueError(f"memory contract: unknown key {key!r} in {spec!r}; regions are {CONFIGURABLE}")
        return cls(**values, layouts=layouts)

    @classmethod
    def from_record(cls, record) -> "MemoryContract":
        """Read the field from a saved kernel or run_options dict; absent (legacy) = frame-preserving."""
        return cls.parse((record or {}).get("memory_contract"))

    # ---- queries ------------------------------------------------------------------------
    @property
    def name(self) -> str:
        """The preset name, or the nearest preset with the differing regions spelled out."""
        mine = {r: getattr(self, r) for r in CONFIGURABLE}
        layouts = "" if self.layouts == LAYOUTS else f",layouts={self.layouts[0] if len(self.layouts) == 1 else 'both'}"
        best = min(PRESETS, key=lambda p: (sum(PRESETS[p][r] != mine[r] for r in CONFIGURABLE), p != DEFAULT_PRESET))
        diff = [f"{r}={mine[r]}" for r in CONFIGURABLE if PRESETS[best][r] != mine[r]]
        return ",".join([best, *diff]) + layouts

    def may_write(self, region: str, *, values_only: bool = True) -> bool:
        """May a kernel built under this contract leave `region` changed at exit?

        Writes that are restored on every path (borrows) are allowed in any region."""
        if region == "values" or (region == "indices" and not values_only):
            return True
        if region not in CONFIGURABLE:
            raise ValueError(f"unknown memory region {region!r}; expected one of {REGIONS}")
        return getattr(self, region) == MAY_OVERWRITE

    def require_write(self, region: str, *, what: str = "a store", values_only: bool = True) -> None:
        if not self.may_write(region, values_only=values_only):
            raise ContractViolation(
                f"{what} overwrites the {region} region, which memory contract {self.name!r} preserves; "
                f"build with --memory-contract graded (or '{self.name.split(',')[0]},{region}={MAY_OVERWRITE}') "
                f"to allow it")

    def preserved_regions(self, *, values_only: bool = True) -> tuple:
        return tuple(r for r in CONFIGURABLE if not self.may_write(r, values_only=values_only))

    def to_json(self) -> dict:
        return {"preset": self.name.split(",")[0], "name": self.name,
                "regions": {r: getattr(self, r) for r in CONFIGURABLE}, "layouts": list(self.layouts)}


# =============================================================================
# Final-memory check (the validator's enforcement)
# =============================================================================

def region_ranges(entry: list) -> dict:
    """Address ranges of every region, from the entry image's header (either layout)."""
    n_nodes, batch, forest_p, idx_p, val_p = entry[1], entry[2], entry[4], entry[5], entry[6]
    return {
        "header": range(0, forest_p),
        "tree": range(forest_p, forest_p + n_nodes),
        "indices": range(idx_p, idx_p + batch),
        "values": range(val_p, val_p + batch),
        "extra_room": range(val_p + batch, len(entry)),
    }


def memory_effects(entry: list, final: list, written=None) -> dict:
    """Per region: words whose final value differs from the entry (`changed`) and, when the
    stored addresses are given, words ever stored to (`written`; written but unchanged = borrowed
    and restored, or rewritten with the same value)."""
    effects = {}
    for region, span in region_ranges(entry).items():
        changed = [a for a in span if final[a] != entry[a]]
        item = {"words": len(span), "changed": len(changed), "first_changed": changed[0] if changed else None}
        if written is not None:
            item["written"] = sum(1 for a in written if a in span)
        effects[region] = item
    return effects


def violations(contract: MemoryContract, effects: dict, *, values_only: bool = True) -> list:
    return [f"{r}: {effects[r]['changed']} of {effects[r]['words']} words changed (first at address "
            f"{effects[r]['first_changed']})" for r in contract.preserved_regions(values_only=values_only)
            if effects[r]["changed"]]


def satisfied_presets(effects_list, *, values_only: bool = True) -> list:
    """Presets every sample satisfies, strongest first: the measured label of a kernel."""
    return [name for name in PRESETS
            if all(not violations(MemoryContract.preset(name), e, values_only=values_only) for e in effects_list)]


def _model(layout):
    if layout == "frozen7":
        from upstream.tests import frozen_problem as model
    else:
        import problem as model
    return model


def run_and_check(instrs, contract: MemoryContract, *, forest_height: int, batch_size: int, rounds: int,
                  seeds=(123, 9241), values_only: bool = True, scratch_size=None, max_steps: int = 1_000_000) -> dict:
    """Run the kernel on every layout of the contract and every seed; compare the outputs with
    reference_kernel2 and every preserved region with the entry image.

    Returns {"ok", "samples": [...], "violations": [...], "satisfies": [...], "contract": name}.
    A sample that faults or mismatches its outputs is reported, not raised. Sampled: the check
    covers the executed path of each listed seed and layout, not every input."""
    samples, problems = [], []
    state = random.getstate()
    try:
        for layout in contract.layouts:
            model = _model(layout)
            for seed in seeds:
                random.seed(seed)
                forest = model.Tree.generate(forest_height)
                inp = model.Input.generate(forest, batch_size, rounds)
                entry = model.build_mem_image(forest, inp)
                kwargs = {} if scratch_size is None else {"scratch_size": scratch_size}
                machine = model.Machine(entry, list(instrs), model.DebugInfo(scratch_map={}),
                                        n_cores=model.N_CORES, **kwargs)
                machine.enable_pause = False
                machine.enable_debug = False
                machine.prints = False
                written = set()
                store, step, count = machine.store, machine.step, [0]

                def track_store(core, *slot, _store=store, _m=machine):
                    _store(core, *slot)
                    written.update(_m.mem_write)

                def bounded(bundle, core, _step=step):
                    count[0] += 1
                    if count[0] > max_steps:
                        raise RuntimeError(f"execution exceeded {max_steps} steps")
                    return _step(bundle, core)

                machine.store, machine.step = track_store, bounded
                sample = {"layout": layout, "seed": seed}
                try:
                    machine.run()
                except Exception as exc:  # a kernel that assumes the other layout faults here
                    sample["error"] = f"{type(exc).__name__}: {exc}"
                    problems.append(f"{layout} seed {seed}: execution failed ({sample['error']})")
                    samples.append(sample)
                    continue
                ref = list(model.reference_kernel2(list(entry)))[-1]
                v, i = ref[6], ref[5]
                outputs_ok = machine.mem[v:v + batch_size] == ref[v:v + batch_size] and (
                    values_only or machine.mem[i:i + batch_size] == ref[i:i + batch_size])
                effects = memory_effects(entry, machine.mem, written)
                bad = violations(contract, effects, values_only=values_only)
                sample.update(outputs_ok=outputs_ok, effects=effects, violations=bad, cycles=machine.cycle)
                if not outputs_ok:
                    problems.append(f"{layout} seed {seed}: output {'values' if values_only else 'values or indices'} differ")
                problems.extend(f"{layout} seed {seed}: {b}" for b in bad)
                samples.append(sample)
    finally:
        random.setstate(state)
    ran = [s["effects"] for s in samples if "effects" in s]
    return {"contract": contract.name, "ok": not problems, "violations": problems, "samples": samples,
            "satisfies": satisfied_presets(ran, values_only=values_only) if len(ran) == len(samples) else []}


def format_effects(report: dict) -> str:
    """One line per region: words changed / ever written, max over samples."""
    ran = [s for s in report["samples"] if "effects" in s]
    if not ran:
        return "no sample ran"
    parts = []
    for region in REGIONS:
        changed = max(s["effects"][region]["changed"] for s in ran)
        written = max(s["effects"][region].get("written", 0) for s in ran)
        parts.append(f"{region} {changed} changed/{written} written")
    layouts = ",".join(sorted({s["layout"] for s in report["samples"]}))
    return f"[{layouts}] " + "; ".join(parts)
