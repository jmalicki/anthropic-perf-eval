"""Check that the native calibration binds the source before projection."""

import unittest

from ortools.sat import cp_model_pb2

from endpoint import read_model
from startup_static_lp import HERE, reconstruct


class StartupStaticLpCases(unittest.TestCase):
    def test_rejects_native_metadata_substitution(self):
        raw = read_model(HERE / "native-control.pb.gz")
        changed = cp_model_pb2.CpModelProto.FromString(raw)
        # This metadata is discarded by the Boolean projection. The raw
        # source-specific certificate must still reject its substitution.
        changed.name += "_different_source"
        with self.assertRaisesRegex(ValueError, "unexpected native source digest"):
            reconstruct(changed.SerializeToString(deterministic=True))


if __name__ == "__main__":
    unittest.main()
