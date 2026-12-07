"""This benchmark as an instance of the generic memory contract (docs/EXECUTION_CONTRACT.md).

Regions, resolved from the entry image's own header words, so the same names cover the upstream
7-word image (``frozen7``) and this repository's 8-word one (``local8``):

    header      words [0, forest_values_p)                 input
    tree        n_nodes words at forest_values_p           input (forest values)
    indices     batch_size words at inp_indices_p          input; output under --full-output
    values      batch_size words at inp_values_p           input and output
    extra_room  every word after the values                workspace, local8 only: the frozen7 image
                                                           ends at the values (2,566 words at the
                                                           benchmark size), so there it is empty

Presets: ``frame-preserving`` (default: what native kernels rely on) and ``graded`` (exactly what
the upstream harness observes: the output values).
"""
from __future__ import annotations

import random

from . import MAY_OVERWRITE, MUST_EQUAL, PRESERVED, MemoryContract, ProblemInstance, RegionDecl, register

HEADER, TREE, INDICES, VALUES, EXTRA_ROOM = "header", "tree", "indices", "values", "extra_room"
HEADER_MATCHES_SHAPE = "header-matches-shape"
HEADER_SHAPE_FIELDS = ("rounds", "n_nodes", "batch_size", "forest_height")  # header words 0-3


class TreeHashBenchmark(ProblemInstance):
    name = "tree-hash"
    regions = (
        RegionDecl(HEADER, input=True),
        RegionDecl(TREE, input=True),
        RegionDecl(INDICES, input=True, output="reference_kernel2 final indices (--full-output)",
                   conditional_output=True),
        RegionDecl(VALUES, input=True, output="reference_kernel2 final values"),
        RegionDecl(EXTRA_ROOM, input=False),
    )
    layouts = ("frozen7", "local8")
    presets = {
        # Header and tree intact (a restored borrow, such as the tree packet lease, is allowed);
        # the index array is unobserved under values-only and native packet records live there;
        # the extra room is the problem's workspace.
        "frame-preserving": {HEADER: PRESERVED, TREE: PRESERVED, INDICES: MAY_OVERWRITE,
                             VALUES: MUST_EQUAL, EXTRA_ROOM: MAY_OVERWRITE},
        # Only the output values are observed.
        "graded": {HEADER: MAY_OVERWRITE, TREE: MAY_OVERWRITE, INDICES: MAY_OVERWRITE,
                   VALUES: MUST_EQUAL, EXTRA_ROOM: MAY_OVERWRITE},
    }
    default_preset = "frame-preserving"
    enforced_preconditions = (HEADER_MATCHES_SHAPE,)
    preconditions = {
        # Enforced: a kernel that declares it may specialise on the header values (ALU derivations
        # from header lanes); validation refuses entries whose header words 0-3 differ.
        "header-matches-shape": "header words 0-3 equal rounds, n_nodes, batch_size, forest_height of the build",
        # Named only: assumed by today's emitters without being declared, not recorded or checked.
        "indices-start-at-zero": "every input index is 0 (mirrored index form, pruned index loads, root broadcast)",
        "tree-is-perfect": "n_nodes = 2^(forest_height+1) - 1, heap order (child 2i+1, 2i+2)",
        "pointers-from-header": "forest_values_p, inp_indices_p, inp_values_p are read from header words 4-6",
        "word-values": "every memory word is a 32-bit unsigned value",
    }

    def region_exists(self, region, layout):
        # upstream build_mem_image assigns the values with mem[inp_values_p:] = values, which
        # truncates the image at the end of the values: no extra room on the frozen layout
        return not (region == EXTRA_ROOM and layout == "frozen7")

    def resolve_precondition(self, name, shape):
        if name != HEADER_MATCHES_SHAPE:
            raise ValueError(f"precondition {name!r} cannot be resolved")
        h = shape["forest_height"]
        return {"rounds": shape["rounds"], "n_nodes": shape.get("n_nodes", 2 ** (h + 1) - 1),
                "batch_size": shape["batch_size"], "forest_height": h}

    def check_precondition(self, name, value, layout, entry):
        if name != HEADER_MATCHES_SHAPE:
            raise ValueError(f"precondition {name!r} cannot be checked")
        expected = [value[k] for k in HEADER_SHAPE_FIELDS]
        actual = list(entry[:4])
        if actual != expected:
            return f"expected header words 0-3 {dict(zip(HEADER_SHAPE_FIELDS, expected))}, entry has {actual}"
        return None

    @staticmethod
    def _model(layout):
        if layout == "frozen7":
            from upstream.tests import frozen_problem as model
        elif layout == "local8":
            import problem as model
        else:
            raise ValueError(f"unknown layout {layout!r}")
        return model

    def ranges(self, layout, entry):
        n_nodes, batch, forest_p, idx_p, val_p = entry[1], entry[2], entry[4], entry[5], entry[6]
        return {HEADER: range(0, forest_p), TREE: range(forest_p, forest_p + n_nodes),
                INDICES: range(idx_p, idx_p + batch), VALUES: range(val_p, val_p + batch),
                EXTRA_ROOM: range(val_p + batch, len(entry))}

    def entry(self, layout, seed, shape):
        model = self._model(layout)
        random.seed(seed)
        forest = model.Tree.generate(shape["forest_height"])
        inp = model.Input.generate(forest, shape["batch_size"], shape["rounds"])
        return model.build_mem_image(forest, inp)

    def reference(self, layout, entry, shape):
        return list(self._model(layout).reference_kernel2(list(entry)))[-1]

    def execute(self, layout, entry, instrs, *, scratch_size=None, max_steps=1_000_000):
        model = self._model(layout)
        kwargs = {} if scratch_size is None else {"scratch_size": scratch_size}
        machine = model.Machine(entry, list(instrs), model.DebugInfo(scratch_map={}), n_cores=model.N_CORES, **kwargs)
        machine.enable_pause = False
        machine.enable_debug = False
        machine.prints = False
        written: set = set()
        store, step, count = machine.store, machine.step, [0]

        def track_store(core, *slot):
            store(core, *slot)
            written.update(machine.mem_write)

        def bounded(bundle, core):
            count[0] += 1
            if count[0] > max_steps:
                raise RuntimeError(f"execution exceeded {max_steps} steps")
            return step(bundle, core)

        machine.store, machine.step = track_store, bounded
        machine.run()
        return machine.mem, written


BENCHMARK = register(TreeHashBenchmark())


def observe_indices(contract: MemoryContract, values_only: bool) -> MemoryContract:
    """Apply the output contract: under --full-output the index array is an output (must-equal),
    whatever the memory contract says about it; under values-only it keeps its rule."""
    return contract if values_only else contract.with_rule(INDICES, MUST_EQUAL)


def shape(forest_height: int, batch_size: int, rounds: int, n_nodes: int | None = None) -> dict:
    out = {"forest_height": forest_height, "batch_size": batch_size, "rounds": rounds}
    if n_nodes is not None:
        out["n_nodes"] = n_nodes
    return out


def perfect_tree_shape(forest_height: int, batch_size: int, rounds: int) -> dict:
    """Shape of the input generated by the two benchmark simulators."""
    return BENCHMARK.resolve_precondition(HEADER_MATCHES_SHAPE, shape(forest_height, batch_size, rounds))


def require_matching_shape(expected: dict, metadata: dict, source: str) -> None:
    """Reject explicit metadata that conflicts with the generated benchmark header."""
    declarations = [(source, metadata)]
    contract = metadata.get("memory_contract")
    preconditions = contract.get("preconditions") if isinstance(contract, dict) else None
    declared = preconditions.get(HEADER_MATCHES_SHAPE) if isinstance(preconditions, dict) else None
    if declared is not None:
        location = f"{source} {HEADER_MATCHES_SHAPE}"
        if not isinstance(declared, dict):
            raise ValueError(f"{location} must be an object")
        declarations.append((location, declared))
    for location, declaration in declarations:
        for field in HEADER_SHAPE_FIELDS:
            actual = declaration.get(field)
            if actual is not None and (type(actual) is not int or actual != expected[field]):
                raise ValueError(f"{location} {field}={actual!r} conflicts with benchmark header {field}={expected[field]}")


def header_shape(contract: MemoryContract) -> dict | None:
    """The header shape a kernel is specialised to: {rounds, n_nodes, batch_size, forest_height}
    when the contract declares header-matches-shape (resolved), else None. Emitters that derive
    values from header words are off when this is None."""
    return contract.precondition(HEADER_MATCHES_SHAPE) if contract.problem == BENCHMARK.name else None
