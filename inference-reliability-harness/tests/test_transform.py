import asyncio
import unittest

from reliability_harness.api import default_registry


class TransformTests(unittest.TestCase):
    def evaluate(self, value, expression):
        handler = default_registry(operation_adapter="http").resolve("kernel.transform").handler
        return asyncio.run(handler({"value": value, "jq": expression}, None))

    def test_resource_arithmetic_preserves_intermediate_peak(self):
        self.assertEqual(self.evaluate({"baseline": 100, "samples": [103, 108, 118, 100]},
                                       ".baseline as $b | [.samples[] - $b] | max"), 18)

    def test_arbitrary_json_and_no_external_inputs(self):
        self.assertEqual(self.evaluate([3, 1, 2], "{sorted: sort, count: length}"),
                         {"sorted": [1, 2, 3], "count": 3})
        self.assertIsNone(self.evaluate({}, "null"))
        for expression in ("empty", "1,2", "env", "now", "input"):
            with self.subTest(expression=expression), self.assertRaises(ValueError):
                self.evaluate({}, expression)
