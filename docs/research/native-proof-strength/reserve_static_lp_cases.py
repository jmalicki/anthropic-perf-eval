"""Verify the reserve replay rejects a substituted startup certificate."""

import json
import unittest

from endpoint import WEIGHTED_CAPACITY
from reserve_static_lp import HERE, SOURCE_SHA, source_transfer_certificate


class ReserveStaticLpCases(unittest.TestCase):
    def test_rejects_coordinated_head_and_budget_mutation(self):
        receipt = (HERE / "transfer-service-receipt.json").read_bytes()
        original = source_transfer_certificate(receipt, SOURCE_SHA)
        self.assertEqual(original["rows"]["arithmetic"]["head"]["upper"], 76)

        substituted = json.loads(receipt)
        certificate = substituted["full_size"]["certificate"]
        row = certificate["rows"]["arithmetic"]
        row["head"]["upper"] -= 1
        row["rhs"] += 1
        self.assertEqual(certificate["source_sha256"], SOURCE_SHA)
        self.assertEqual(
            row["rhs"],
            row["source_work_constant"]
            + WEIGHTED_CAPACITY * (row["head"]["width"] + row["tail"]["width"])
            - row["head"]["upper"]
            - row["tail"]["upper"],
        )
        self.assertEqual(WEIGHTED_CAPACITY * 882 - row["rhs"], 52)
        with self.assertRaisesRegex(ValueError, "unexpected versioned reserve transfer receipt"):
            source_transfer_certificate(json.dumps(substituted).encode(), SOURCE_SHA)


if __name__ == "__main__":
    unittest.main()
