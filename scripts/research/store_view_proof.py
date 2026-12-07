"""Authenticate physical two-word store views against their full ordered SSA."""

from copy import deepcopy
from dataclasses import dataclass
from hashlib import sha256
import json

from problem import SCRATCH_SIZE
from scripts.research.affine_select_repack import layouts
from scripts.research.frame_provenance import Word, bundle_effect, commit, constant
from scripts.research.frozen_region import straight_line_slot_effects
from solver.memory_contract.benchmark import perfect_tree_shape, require_matching_shape
from verification.kernel_dataflow import _WrittenMemory, _check, normalize_ssa_placement
from verification.memory_alias import AliasTerms
from verification.packet_layout_frame import validate_straight_line_tape


def digest(code):
    """Physical identity includes the engine iteration order within bundles."""
    return sha256(json.dumps(code, separators=(",", ":")).encode()).hexdigest()


def _prove_total(kernel, size):
    """Establish in-bounds memory and scratch behavior on both complete layouts."""
    code = kernel["instrs"]
    validate_straight_line_tape(code)
    # Check the entire evaluated scratch footprint, including ignored store padding.
    for tick, bundle in enumerate(code):
        for engine, slots in bundle.items():
            for slot in slots:
                writes, reads = straight_line_slot_effects(engine, slot)
                if any(not 0 <= start < start + width <= size for start, width in writes + reads):
                    raise ValueError(f"full scratch operand outside the machine at tick {tick}")
    for layout in layouts(kernel, require_complete=True):
        header = layout.header()
        words = [constant(v) for v in header] + [Word(origin=a) for a in range(len(header), layout.size)]
        words[layout.idx_p : layout.val_p] = [constant(0)] * layout.batch_size
        scratch = [constant(0)] * size
        for tick, bundle in enumerate(code):
            event = bundle_effect(bundle, scratch, words, tick=tick)
            commit(event, scratch, words)


def _keys(code):
    slots = {}
    locations = {}
    index = 0
    for tick, bundle in enumerate(code):
        for engine, entries in bundle.items():
            for position, slot in enumerate(entries):
                key = tick, engine, tuple(slot)
                slots.setdefault(key, []).append(index)
                locations[index] = tick, engine, position
                index += 1
    return slots, locations


def _prove_dataflow(kernel, ssa):
    for layout in layouts(kernel, require_complete=True):
        terms = AliasTerms()
        header = layout.header()
        report = _check(kernel["instrs"], ssa, terms, _WrittenMemory(terms, header), _WrittenMemory(terms, header))
        if not report.ok or report.unproven_bool_conds:
            findings = ", ".join(f"{f.kind}: {f.message}" for f in report.findings[:3])
            raise ValueError(f"SSA store-view validation failed ({findings or 'unproved condition'})")


@dataclass(frozen=True)
class StoreViewProof:
    """Store-read projection bound to one exact physical source and ordered SSA."""

    source: str
    size: int
    views: tuple[tuple[int, int], ...]
    bindings: tuple[tuple[int, int], ...]
    _kernel: dict
    _ssa: dict

    @classmethod
    def validate(cls, kernel, sched, *, scratch_size=SCRATCH_SIZE):
        ssa = normalize_ssa_placement(sched)
        if ssa.get("subprogram"):
            raise ValueError("store views require complete, closed SSA")
        if not 0 < scratch_size <= SCRATCH_SIZE:
            raise ValueError("invalid physical scratch capacity")
        opts = ssa.get("run_options") or {}
        if any(
            type(opts.get(k)) is not int or opts[k] != kernel.get(k) for k in ("forest_height", "batch_size", "rounds")
        ):
            raise ValueError("store views require matching complete benchmark shapes")
        shape = perfect_tree_shape(opts["forest_height"], opts["batch_size"], opts["rounds"])
        for label, record in (("run_options", opts), ("SSA", ssa), ("kernel", kernel)):
            require_matching_shape(shape, record, label)
        _prove_total(kernel, scratch_size)
        code = kernel["instrs"]
        slots, locations = _keys(code)
        positions = {}
        active = {}
        views = []
        for op in ssa["ssa_ops"]:
            if op.get("cycle") is not None and op["cycle"] < 0:
                continue
            ident = op["id"]
            if ident in active:
                raise ValueError("duplicate active SSA op id")
            active[ident] = op
            if "vstore_view" in op or "vstore_padding" in op or op["opcode"] == "demanded_packet_select":
                positions[ident] = None
                if "vstore_view" in op:
                    views.append(ident)
        for op in ssa.get("ops", ()):
            ident = op["id"]
            if ident not in positions:
                continue
            source = active[ident]
            engine, opcode = (
                ("flow", "vselect") if source["opcode"] == "demanded_packet_select" else ("store", "vstore")
            )
            if positions[ident] is not None or op["engine"] != engine or op["opcode"] != opcode:
                raise ValueError("duplicate or invalid lowered store-view proof binding")
            operation, *args = op["slot"]
            key = op["cycle"], engine, (operation, *map(int, args))
            matches = slots.get(key, ())
            if operation != opcode or len(matches) != 1 or source.get("cycle") != op["cycle"]:
                raise ValueError(f"SSA op {ident} does not bind one exact lowered slot")
            positions[ident] = matches[0]
        if not views or any(index is None for index in positions.values()):
            raise ValueError("no store views or a missing physical proof binding")
        if len(set(positions.values())) != len(positions):
            raise ValueError("multiple proof bindings at one physical issue")
        _prove_dataflow(kernel, ssa)
        view_locations = tuple(
            sorted((locations[positions[ident]][0], locations[positions[ident]][2]) for ident in views)
        )
        return cls(
            digest(code),
            scratch_size,
            view_locations,
            tuple(sorted(positions.items())),
            {k: v for k, v in kernel.items() if k != "instrs"},
            deepcopy(ssa),
        )

    def recheck(self, result, ops, clocks):
        """Rebind the same proof to relocated slots and check ordered SSA again."""
        by_id = {}
        slots, _ = _keys(result)
        for ident, index in self.bindings:
            op = ops[index]
            key = clocks[index], op.engine, tuple(op.slot)
            if len(slots.get(key, ())) != 1:
                raise ValueError(f"rebinding changed or lost lowered slot for SSA op {ident}")
            by_id[ident] = key
        lowered = []
        for op in self._ssa["ops"]:
            if op["id"] in by_id:
                tick, _, slot = by_id[op["id"]]
                op = {**op, "cycle": tick, "slot": [slot[0], *map(str, slot[1:])]}
            lowered.append(op)
        kernel = self._kernel | {"instrs": result}
        _prove_total(kernel, self.size)
        _prove_dataflow(kernel, self._ssa | {"ops": lowered})
