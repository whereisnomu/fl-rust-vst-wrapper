import unittest
from unittest.mock import patch
import wrapper_batch as batch


class WrapperBatchTests(unittest.TestCase):
    def test_only_rust_route(self):
        item = {"name": "Example", "entry": "Effects/Example.fst"}
        with patch.object(batch.matrix, "run", return_value={"status": "signal"}) as run:
            node = batch.check(item, 35)
        run.assert_called_once_with(item, "rust", 35)
        self.assertEqual(node.get("outcome"), "signal")
        self.assertIsNotNone(node.find("rust"))
        self.assertIsNone(node.find("direct"))

    def test_failure_preserved(self):
        with patch.object(batch.matrix, "run", return_value={"status": "timeout"}):
            self.assertEqual(batch.check({"name": "Example"}, 1).get("outcome"), "timeout")


if __name__ == "__main__":
    unittest.main()
