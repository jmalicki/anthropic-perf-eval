from generate_ssa_kernel import validate_kernel
from perf_takehome import KernelBuilder


def test_submission_builder_writes_only_the_value_vector(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    builder = KernelBuilder()
    builder.build_kernel(forest_height=3, n_nodes=15, batch_size=8, rounds=1)

    stores = [slot for bundle in builder.instrs for slot in bundle.get("store", [])]
    assert len(stores) == 1
    assert stores[0][0] == "vstore"
    assert validate_kernel(builder.instrs, 3, 8, 1, 123, values_only=True)
