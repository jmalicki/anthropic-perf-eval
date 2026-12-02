"""Problem-independent memory contract (docs/EXECUTION_CONTRACT.md).

A *problem instance* declares the named regions of its memory image (address ranges resolved per
layout from the entry image) and, per region, whether it is input (readable at entry) and whether
it is output (compared at exit). A *contract* gives every declared region a rule:

    final            preserved      final contents equal the entry contents
                     may-overwrite  final contents unconstrained
                     must-equal     final contents equal the instance's reference (an output)
    restore_allowed  under preserved: may the kernel store into the region if the entry value is
                     back at exit on every path (a borrow)? Ignored by the other modes.

plus the layouts it holds on, the observation points (when memory is observed: at the end, or also
at pause/yield points; scratch is always private), and the preconditions the kernel relies on.

A *precondition* is a named predicate over the entry image (and layout) that the instance declares.
A contract that declares one records its value (resolved from the build's own parameters, never
from literals); validation refuses to run the kernel on a sampled entry that violates it, and the
kernel may specialise on it. Instances may also name preconditions they do not yet enforce; those
cannot be declared. Presets are named rule sets declared by the instance.

Nothing in this module names a region of a particular problem. The validator
(:func:`run_and_check`), the write-permission API (:meth:`MemoryContract.may_write`,
:meth:`MemoryContract.require_write`) and the report work on any registered instance; this
benchmark's instance is :mod:`solver.memory_contract.benchmark`. A record without a ``problem``
field (and a missing record) is the default instance's default preset.
"""
from __future__ import annotations

import dataclasses
import json
import random
from dataclasses import dataclass

PRESERVED = "preserved"
MAY_OVERWRITE = "may-overwrite"
MUST_EQUAL = "must-equal"
FINAL_MODES = (PRESERVED, MAY_OVERWRITE, MUST_EQUAL)

RECORD_KEYS = frozenset(
    {"problem", "preset", "name", "regions", "layouts", "observation", "preconditions", "absent_regions"}
)
"""Keys of the dict form (``to_json``); any other key is an error (a misspelt key must not drop a rule)."""

DEFAULT_PROBLEM = "tree-hash"
"""Instance used for records without a ``problem`` field (every record written before the field)."""


class ContractViolation(ValueError):
    """A write, or a final memory, that the memory contract does not allow."""


@dataclass(frozen=True)
class Rule:
    final: str
    restore_allowed: bool = True

    def __post_init__(self):
        if self.final not in FINAL_MODES:
            raise ValueError(f"memory contract: final rule {self.final!r}; expected one of {FINAL_MODES}")

    def to_json(self) -> dict:
        return {"final": self.final, "restore_allowed": self.restore_allowed}

    @classmethod
    def parse(cls, value) -> "Rule":
        if isinstance(value, Rule):
            return value
        if isinstance(value, str):  # shorthand: "preserved", "may-overwrite", "must-equal"
            return cls(value)
        if isinstance(value, dict):
            unknown = set(value) - {"final", "restore_allowed"}
            if unknown:
                raise ValueError(f"memory contract: unknown rule fields {sorted(unknown)}")
            restore = value.get("restore_allowed", True)
            if not isinstance(restore, bool):
                raise ValueError(f"memory contract: restore_allowed must be true or false, got {restore!r}")
            return cls(value["final"], restore)
        raise ValueError(f"memory contract: cannot read rule {value!r}")


@dataclass(frozen=True)
class RegionDecl:
    """A region a problem declares. ``input``: its entry contents are problem input (readable
    initially). ``output``: how it is observed at exit (None: not observed; else a description of
    the comparison, e.g. "reference"). ``conditional_output``: the region is an output only under
    some output contracts (a contract may then give it another rule); every other output region
    must be ``must-equal`` in every contract. Addresses come from :meth:`ProblemInstance.ranges`."""

    name: str
    input: bool
    output: str | None = None
    conditional_output: bool = False


class ProblemInstance:
    """Declaration of one problem. Subclasses set the class attributes and implement the four
    methods; :func:`register` makes the instance available to records by name."""

    name: str
    regions: tuple[RegionDecl, ...]
    layouts: tuple[str, ...]
    presets: dict[str, dict]
    default_preset: str
    preconditions: dict[str, str] = {}
    """Facts about the input, by name, with a description. Only those in
    ``enforced_preconditions`` can be declared by a contract; the rest are named for the future."""
    enforced_preconditions: tuple[str, ...] = ()

    def resolve_precondition(self, name: str, shape: dict):
        """The value a build of this shape declares for precondition `name` (JSON-able)."""
        raise NotImplementedError

    def check_precondition(self, name: str, value, layout: str, entry: list) -> str | None:
        """None when the entry satisfies the precondition, else a message with expected and actual."""
        raise NotImplementedError

    def ranges(self, layout: str, entry: list) -> dict[str, range]:
        """Address range of every declared region in this entry image."""
        raise NotImplementedError

    def entry(self, layout: str, seed: int, shape: dict) -> list:
        """A sample entry image."""
        raise NotImplementedError

    def reference(self, layout: str, entry: list, shape: dict) -> list:
        """The reference final memory for this entry (compared on must-equal regions)."""
        raise NotImplementedError

    def execute(self, layout: str, entry: list, instrs, *, scratch_size=None, max_steps=1_000_000):
        """Run a kernel; return (final memory, set of addresses ever stored to)."""
        raise NotImplementedError

    def region_exists(self, region: str, layout: str) -> bool:
        """Whether `region` has any words on `layout`. A region absent on a layout the contract
        targets cannot be written or borrowed there (a store would land outside the image)."""
        return True

    def region_names(self) -> tuple[str, ...]:
        return tuple(r.name for r in self.regions)


_INSTANCES: dict[str, ProblemInstance] = {}


def register(instance: ProblemInstance) -> ProblemInstance:
    names = instance.region_names()
    if len(set(names)) != len(names):
        raise ValueError(f"{instance.name}: duplicate region names")
    for preset, rules in instance.presets.items():
        if set(rules) != set(names):
            raise ValueError(f"{instance.name}: preset {preset!r} must give a rule for every region {names}")
    _INSTANCES[instance.name] = instance
    return instance


def instance(name: str | None = None) -> ProblemInstance:
    name = name or DEFAULT_PROBLEM
    if name not in _INSTANCES and name == DEFAULT_PROBLEM:
        from . import benchmark  # noqa: F401  (registers the default instance)
    if name not in _INSTANCES:
        raise ValueError(f"unknown memory-contract problem {name!r}; registered: {sorted(_INSTANCES)}")
    return _INSTANCES[name]


@dataclass(frozen=True)
class MemoryContract:
    problem: str
    rules: tuple[tuple[str, Rule], ...]
    layouts: tuple[str, ...]
    observation: str = "final"
    preconditions: tuple[tuple[str, str | None], ...] = ()
    """(name, value as canonical JSON, or None while unresolved), sorted by name."""

    def __post_init__(self):
        inst = instance(self.problem)
        names = [name for name, _ in self.rules]
        if sorted(names) != sorted(inst.region_names()):
            raise ValueError(f"memory contract for {self.problem}: rules for {names}, expected {inst.region_names()}")
        if not self.layouts or any(lay not in inst.layouts for lay in self.layouts):
            raise ValueError(f"memory contract: layouts {self.layouts!r}; expected a subset of {inst.layouts}")
        for name, rule in self.rules:
            decl = next(r for r in inst.regions if r.name == name)
            if rule.final == MUST_EQUAL and decl.output is None:
                raise ValueError(f"memory contract: region {name!r} is not an output of {self.problem}; "
                                 f"it cannot be {MUST_EQUAL}")
            if decl.output is not None and not decl.conditional_output and rule.final != MUST_EQUAL:
                raise ValueError(f"memory contract: region {name!r} is an output of {self.problem} and must be "
                                 f"{MUST_EQUAL}; a contract cannot stop an output being compared")
        for name, _ in self.preconditions:
            if name not in inst.preconditions:
                raise ValueError(f"memory contract: unknown precondition {name!r} of {self.problem}; "
                                 f"named: {sorted(inst.preconditions)}")
            if name not in inst.enforced_preconditions:
                raise ValueError(f"memory contract: precondition {name!r} of {self.problem} is named but not "
                                 f"enforced yet, so it cannot be declared")

    # ---- construction -------------------------------------------------------------------
    @classmethod
    def from_rules(cls, problem: str, rules: dict, layouts=None, **kwargs) -> "MemoryContract":
        inst = instance(problem)
        ordered = tuple((r.name, Rule.parse(rules[r.name])) for r in inst.regions)
        return cls(problem, ordered, tuple(layouts) if layouts else inst.layouts, **kwargs)

    @classmethod
    def preset(cls, name: str, problem: str | None = None) -> "MemoryContract":
        inst = instance(problem)
        if name not in inst.presets:
            raise ValueError(f"unknown memory contract preset {name!r} for {inst.name}; "
                             f"expected one of {sorted(inst.presets)}")
        return cls.from_rules(inst.name, inst.presets[name])

    @classmethod
    def parse(cls, spec=None, problem: str | None = None) -> "MemoryContract":
        """None (the instance's default preset), a MemoryContract, the dict of ``to_json``, or a
        string ``PRESET[,REGION=MODE...][,layouts=all|L1+L2]`` where MODE is a final rule,
        optionally ``preserved/no-restore``. An unknown preset, region or mode is an error: a typo
        never weakens or silently changes a contract."""
        if isinstance(spec, MemoryContract):
            return spec
        if isinstance(spec, dict):
            unknown_keys = set(spec) - RECORD_KEYS
            if unknown_keys:
                raise ValueError(f"memory contract: unknown record keys {sorted(unknown_keys)}; "
                                 f"expected some of {sorted(RECORD_KEYS)}")
            inst = instance(spec.get("problem", problem))
            base = cls.preset(spec.get("preset", inst.default_preset), inst.name)
            rules = dict(base.rules)
            given = spec.get("regions") or {}
            unknown = set(given) - set(rules)
            if unknown:
                raise ValueError(f"memory contract: unknown regions {sorted(unknown)} for {inst.name}")
            rules.update({k: Rule.parse(v) for k, v in given.items()})
            given_pre = spec.get("preconditions") or {}
            contract = cls.from_rules(inst.name, rules, spec.get("layouts") or None,
                                  observation=spec.get("observation", "final"),
                                  preconditions=tuple(sorted((k, _canonical(v)) for k, v in given_pre.items())))
            if "absent_regions" in spec and spec["absent_regions"] != contract.absent_regions():
                raise ValueError(f"memory contract: absent_regions {spec['absent_regions']} do not match "
                                 f"{contract.absent_regions()} for layouts {list(contract.layouts)}")
            return contract
        inst = instance(problem)
        if spec is None:
            return cls.preset(inst.default_preset, inst.name)
        tokens = [t.strip() for t in str(spec).split(",") if t.strip()]
        preset = inst.default_preset
        if tokens and "=" not in tokens[0]:
            preset, tokens = tokens[0], tokens[1:]
        rules = dict(cls.preset(preset, inst.name).rules)
        layouts: tuple[str, ...] | None = None
        pre: dict[str, str | None] = {}
        for token in tokens:
            key, sep, value = token.partition("=")
            if not sep:
                raise ValueError(f"memory contract: {token!r} in {spec!r} is not KEY=VALUE")
            if key == "pre":  # declared; its value comes from the build (resolve), never the spec
                pre[value] = None
            elif key == "layouts":
                layouts = inst.layouts if value == "all" else tuple(value.split("+"))
            elif key in rules:
                final, _, flag = value.partition("/")
                if flag not in ("", "no-restore"):
                    raise ValueError(f"memory contract: unknown flag {flag!r} in {token!r}")
                rules[key] = Rule(final, restore_allowed=flag != "no-restore")
            else:
                raise ValueError(f"memory contract: unknown key {key!r} in {spec!r}; regions of "
                                 f"{inst.name} are {inst.region_names()}")
        return cls.from_rules(inst.name, rules, layouts, preconditions=tuple(sorted(pre.items())))

    @classmethod
    def from_record(cls, record) -> "MemoryContract":
        """The ``memory_contract`` field of a saved kernel or run_options; absent = the default
        instance's default preset (every file written before the field existed)."""
        return cls.parse((record or {}).get("memory_contract"))

    # ---- queries ------------------------------------------------------------------------
    @property
    def instance(self) -> ProblemInstance:
        return instance(self.problem)

    def rule(self, region: str) -> Rule:
        for name, rule in self.rules:
            if name == region:
                return rule
        raise ValueError(f"unknown memory region {region!r} of {self.problem}; "
                         f"expected one of {self.instance.region_names()}")

    def with_rule(self, region: str, rule) -> "MemoryContract":
        self.rule(region)
        rules = tuple((n, Rule.parse(rule) if n == region else r) for n, r in self.rules)
        return MemoryContract(self.problem, rules, self.layouts, self.observation, self.preconditions)

    def absent_on(self, region: str) -> tuple[str, ...]:
        """Target layouts on which `region` has no words (the instance declares this)."""
        self.rule(region)
        return tuple(lay for lay in self.layouts if not self.instance.region_exists(region, lay))

    def absent_regions(self) -> dict[str, list[str]]:
        return {n: list(self.absent_on(n)) for n, _ in self.rules if self.absent_on(n)}

    def may_write(self, region: str) -> bool:
        """May the kernel leave `region` changed at exit (outputs and may-overwrite regions)? Never
        for a region with no words on one of the contract's layouts."""
        return self.rule(region).final != PRESERVED and not self.absent_on(region)

    def may_borrow(self, region: str) -> bool:
        """May the kernel store into `region` at all (a lasting change, or a restored borrow)?"""
        rule = self.rule(region)
        return (rule.final != PRESERVED or rule.restore_allowed) and not self.absent_on(region)

    def require_write(self, region: str, *, what: str = "a store") -> None:
        absent = self.absent_on(region)
        if absent:
            raise ContractViolation(
                f"{what} writes the {region} region, which has no words on layout {', '.join(absent)} of "
                f"{self.problem} (memory contract {self.name!r}); restrict the contract's layouts "
                f"(e.g. layouts={'+'.join(lay for lay in self.layouts if lay not in absent) or '...'}) to use it")
        if not self.may_write(region):
            raise ContractViolation(
                f"{what} overwrites the {region} region, which memory contract {self.name!r} of "
                f"{self.problem} preserves; use a contract with {region}={MAY_OVERWRITE} to allow it")

    # ---- preconditions ------------------------------------------------------------------
    def declares(self, name: str) -> bool:
        return any(n == name for n, _ in self.preconditions)

    def precondition(self, name: str):
        """The declared value of precondition `name` (None if not declared or unresolved)."""
        for n, v in self.preconditions:
            if n == name:
                return None if v is None else json.loads(v)
        return None

    def resolve(self, shape: dict) -> "MemoryContract":
        """Fill every declared precondition's value from the build's shape (a value already in the
        record must agree: a kernel is never relabelled to another shape)."""
        inst, out = self.instance, []
        for name, value in self.preconditions:
            resolved = _canonical(inst.resolve_precondition(name, shape))
            if value is not None and value != resolved:
                raise ValueError(f"precondition {name}: the contract declares {value}, this build is {resolved}")
            out.append((name, resolved))
        return dataclasses.replace(self, preconditions=tuple(out))

    def with_declared(self, other: "MemoryContract") -> "MemoryContract":
        """This contract plus every precondition `other` declares. A precondition both declare
        must agree where both have a value; a value from either side is kept, so a kernel's saved
        precondition can never be dropped or relabelled by an explicit contract."""
        if other.problem != self.problem:
            raise ValueError(f"memory contract: cannot combine preconditions of {self.problem} and {other.problem}")
        merged = dict(self.preconditions)
        for name, value in other.preconditions:
            mine = merged.get(name)
            if mine is not None and value is not None and mine != value:
                raise ValueError(f"precondition {name}: the contract declares {mine}, the kernel was built for {value}")
            merged[name] = mine if mine is not None else value
        return dataclasses.replace(self, preconditions=tuple(sorted(merged.items())))

    def resolve_missing(self, shape: dict) -> "MemoryContract":
        """Fill only the declared preconditions that have no value yet (see :meth:`resolve`)."""
        inst = self.instance
        out = tuple((n, v if v is not None else _canonical(inst.resolve_precondition(n, shape)))
                    for n, v in self.preconditions)
        return dataclasses.replace(self, preconditions=out)

    def check_entry(self, layout: str, entry: list) -> list:
        """Messages for every declared precondition this entry violates (or that is unresolved)."""
        inst, out = self.instance, []
        for name, value in self.preconditions:
            if value is None:
                out.append(f"precondition {name} is declared but has no value (contract not resolved to a build)")
                continue
            msg = inst.check_precondition(name, json.loads(value), layout, entry)
            if msg:
                out.append(f"precondition {name} violated on {layout}: {msg}")
        return out

    def preserved_regions(self) -> tuple[str, ...]:
        return tuple(n for n, r in self.rules if r.final == PRESERVED)

    def output_regions(self) -> tuple[str, ...]:
        return tuple(n for n, r in self.rules if r.final == MUST_EQUAL)

    @property
    def name(self) -> str:
        """The nearest preset with the differing rules spelled out (round-trips through parse)."""
        inst, mine = self.instance, dict(self.rules)

        def cost(preset):
            differing = sum(Rule.parse(inst.presets[preset][n]) != mine[n] for n in mine)
            return (differing, preset != inst.default_preset)
        best = min(inst.presets, key=cost)
        diff = [f"{n}={r.final}{'' if r.restore_allowed else '/no-restore'}"
                for n, r in self.rules if Rule.parse(inst.presets[best][n]) != r]
        if self.layouts != inst.layouts:
            diff.append("layouts=" + "+".join(self.layouts))
        diff.extend(f"pre={n}" for n, _ in self.preconditions)
        return ",".join([best, *diff])

    def to_json(self) -> dict:
        record = {"problem": self.problem, "preset": self.name.split(",")[0], "name": self.name,
                  "regions": {n: r.to_json() for n, r in self.rules}, "layouts": list(self.layouts),
                  "observation": self.observation}
        if self.preconditions:
            record["preconditions"] = {n: None if v is None else json.loads(v) for n, v in self.preconditions}
        absent = self.absent_regions()
        if absent:  # derived from the instance and layouts; carried for the binding's check
            record["absent_regions"] = absent
        return record


def _canonical(value) -> str | None:
    return None if value is None else json.dumps(value, sort_keys=True, separators=(",", ":"))


# =============================================================================
# Validator (problem-independent)
# =============================================================================

def memory_effects(ranges: dict, entry: list, final: list, reference=None, written=None) -> dict:
    """Per region: words whose final value differs from the entry (`changed`), from the reference
    (`wrong`, when a reference is given) and words ever stored to (`written`)."""
    effects = {}
    for region, span in ranges.items():
        changed = [a for a in span if final[a] != entry[a]]
        item = {"words": len(span), "changed": len(changed), "first_changed": changed[0] if changed else None}
        if reference is not None:
            item["wrong"] = sum(1 for a in span if final[a] != reference[a])
        if written is not None:
            item["written"] = sum(1 for a in written if a in span)
        effects[region] = item
    return effects


def violations(contract: MemoryContract, effects: dict) -> list:
    out = []
    for name, rule in contract.rules:
        e = effects[name]
        if rule.final == PRESERVED and e["changed"]:
            out.append(f"{name}: {e['changed']} of {e['words']} words changed (first at address {e['first_changed']})")
        elif rule.final == PRESERVED and not rule.restore_allowed and e.get("written"):
            out.append(f"{name}: {e['written']} words stored to, and the contract allows no restored borrow")
        elif rule.final == MUST_EQUAL and e.get("wrong"):
            out.append(f"{name}: {e['wrong']} of {e['words']} words differ from the reference")
    return out


def satisfied_presets(contract: MemoryContract, effects_list) -> list:
    """Presets of the contract's instance whose rules every sample satisfies, with the contract's
    own output rules: the measured label of a kernel."""
    inst = contract.instance
    found = []
    for preset in inst.presets:
        candidate = MemoryContract.preset(preset, inst.name)
        for name in contract.output_regions():
            candidate = candidate.with_rule(name, contract.rule(name))
        if all(not violations(candidate, e) for e in effects_list):
            found.append(preset)
    return found


def run_and_check(instrs, contract: MemoryContract, *, shape: dict, seeds=(123, 9241), scratch_size=None,
                  max_steps: int = 1_000_000) -> dict:
    """Run the kernel on every layout of the contract and every seed; check every region's rule.

    Returns {"ok", "violations", "samples", "satisfies", "contract", "problem", "seeds"}. A sample
    that faults is reported, not raised. Sampled: the executed paths of these inputs only."""
    inst = contract.instance
    samples, problems = [], []
    state = random.getstate()
    try:
        for layout in contract.layouts:
            for seed in seeds:
                entry = inst.entry(layout, seed, shape)
                sample = {"layout": layout, "seed": seed}
                refused = contract.check_entry(layout, entry)
                if refused:  # the kernel is not run on an input outside its declared preconditions
                    sample["refused"] = refused
                    problems.extend(f"{layout} seed {seed}: {m}" for m in refused)
                    samples.append(sample)
                    continue
                try:
                    final, written = inst.execute(layout, list(entry), instrs, scratch_size=scratch_size,
                                                  max_steps=max_steps)
                except Exception as exc:  # a kernel that assumes another layout faults here
                    sample["error"] = f"{type(exc).__name__}: {exc}"
                    problems.append(f"{layout} seed {seed}: execution failed ({sample['error']})")
                    samples.append(sample)
                    continue
                reference = inst.reference(layout, list(entry), shape)
                effects = memory_effects(inst.ranges(layout, entry), entry, final, reference, written)
                bad = violations(contract, effects)
                sample.update(effects=effects, violations=bad)
                problems.extend(f"{layout} seed {seed}: {b}" for b in bad)
                samples.append(sample)
    finally:
        random.setstate(state)
    ran = [s["effects"] for s in samples if "effects" in s]
    return {"contract": contract.name, "problem": contract.problem, "ok": not problems, "violations": problems,
            "samples": samples, "seeds": list(seeds),
            "satisfies": satisfied_presets(contract, ran) if len(ran) == len(samples) else []}


def precondition_refusals(contract: MemoryContract, *, shape: dict, seeds=(123, 9241)) -> list:
    """Without running anything: messages for every sampled entry (each contract layout and seed)
    that violates a declared precondition. Validation calls this before executing the kernel."""
    out = []
    state = random.getstate()
    try:
        for layout in contract.layouts:
            for seed in seeds:
                entry = contract.instance.entry(layout, seed, shape)
                out.extend(f"{layout} seed {seed}: {m}" for m in contract.check_entry(layout, entry))
    finally:
        random.setstate(state)
    return out


def format_effects(report: dict) -> str:
    """One line: layouts and number of seeds sampled, then per region words changed / ever written
    (maximum over the samples)."""
    ran = [s for s in report["samples"] if "effects" in s]
    layouts = "+".join(dict.fromkeys(s["layout"] for s in report["samples"]))
    head = f"[{layouts}; {len(report.get('seeds', []))} seeds]"
    if not ran:
        return head + " no sample ran"
    parts = [f"{region} {max(s['effects'][region]['changed'] for s in ran)} changed/"
             f"{max(s['effects'][region].get('written', 0) for s in ran)} written" for region in ran[0]["effects"]]
    return head + " " + "; ".join(parts)
