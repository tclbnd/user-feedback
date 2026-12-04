import unittest
from pagedkv import run_scenario


class BasicPagedKVTests(unittest.TestCase):
    def test_allocate_append_free(self):
        ops = [
            {"op": "allocate", "seq_id": "s1", "tokens": [1, 2, 3]},
            {"op": "append", "seq_id": "s1", "token": 4},
            {"op": "free", "seq_id": "s1"},
            {"op": "inspect"},
        ]
        res = run_scenario(4, 2, False, ops)
        self.assertEqual(res[0]["block_table"], [0, 1])
        self.assertEqual(res[3]["free_blocks"], [0, 1, 2, 3])

    def test_duplicate_seq_rejected(self):
        ops = [
            {"op": "allocate", "seq_id": "s1", "tokens": [1]},
            {"op": "allocate", "seq_id": "s1", "tokens": [2]},
        ]
        res = run_scenario(2, 2, False, ops)
        self.assertFalse(res[1]["ok"])
        self.assertEqual(res[1]["error_code"], "SEQ_EXISTS")


if __name__ == "__main__":
    unittest.main()
