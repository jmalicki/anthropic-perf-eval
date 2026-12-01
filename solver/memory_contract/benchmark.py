"""This benchmark as an instance of the generic memory contract (docs/EXECUTION_CONTRACT.md).

Regions, resolved from the entry image's own header words, so the same names cover the upstream
7-word image (``frozen7``) and this repository's 8-word one (``local8``):

    header      words [0, forest_values_p)                 input
    tree        n_nodes words at forest_values_p           input (forest values)
    indices     batch_size words at inp_indices_p          input; output under --full-output
    values      batch_size words at inp_values_p           input and output
    extra_room  every word after the values                workspace (beyond the problem data)

Presets: ``frame-preserving`` (default: what native kernels rely on) and ``graded`` (exactly what
the upstream harness observes: the output values).
"""
from __future__ import annotations

import random

from . import MAY_OVERWRITE, MUST_EQUAL, PRESERVED, MemoryContract, ProblemInstance, RegionDecl, register

HEADER, TREE, INDICES, VALUES, EXTRA_ROOM = "header", "tree", "indices", "values", "extra_room"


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
    preconditions = {
        # What the emitters assume today without declaring it (named here, not yet recorded or checked).
        "indices-start-at-zero": "every input index is 0 (mirrored index form, pruned index loads, root broadcast)",
        "header-matches-shape": "header words 0-3 equal rounds, n_nodes, batch_size, forest_height of the build",
        "tree-is-perfect": "n_nodes = 2^(forest_height+1) - 1, heap order (child 2i+1, 2i+2)",
        "pointers-from-header": "forest_values_p, inp_indices_p, inp_values_p are read from header words 4-6",
        "word-values": "every memory word is a 32-bit unsigned value",
    }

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


def shape(forest_height: int, batch_size: int, rounds: int) -> dict:
    return {"forest_height": forest_height, "batch_size": batch_size, "rounds": rounds}
