import json
import unittest

from test_basic import run_stream


class OwnershipUnderChurn(unittest.TestCase):
    def test_sparse_survivors_and_rebuild(self):
        operations = []
        expected = []
        for cycle in range(3):
            count = 912 + cycle * 127
            y = 10 + cycle
            operations.append(f"BULK_LOAD {count}")
            operations.extend(f"{i} {i} {y} {i + 1} {y + 2}" for i in range(count))
            survivors = [i for i in range(count) if i % 71 == 0]
            operations.extend(f"DELETE {i}" for i in range(count) if i % 71)
            operations.append(f"WINDOW 0 {y} {count} {y + 2}")
            expected.append(survivors)
            operations.extend(f"DELETE {i}" for i in survivors)
            operations.append(f"WINDOW 0 {y} {count} {y + 2}")
            expected.append([])
            operations.extend(["DELETE 0", "INSERT 5000 -1 -1 1 1", "WINDOW 0 0 0 0"])
            expected.append([5000])
        process = run_stream("rstartree_asan", "\n".join(operations) + "\n")
        self.assertEqual(process.returncode, 0, process.stderr)
        self.assertEqual(process.stderr, "")
        self.assertEqual([json.loads(line)["ids"] for line in process.stdout.splitlines()], expected)


if __name__ == "__main__":
    unittest.main()
