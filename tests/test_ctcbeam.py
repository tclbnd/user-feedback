import unittest
from ctcbeam import CTCDecoder


class BasicCTCTests(unittest.TestCase):
    def test_greedy_dedup(self):
        dec = CTCDecoder(["<blk>", "a", "b"], blank_id=0)
        r = dec.greedy([[0.0, 5.0, 0.0], [0.0, 5.0, 0.0], [0.0, 0.0, 5.0]])
        self.assertEqual(r["tokens"], ["a", "b"])

    def test_greedy_all_blank(self):
        dec = CTCDecoder(["<blk>", "a"], blank_id=0)
        r = dec.greedy([[4.0, 0.0], [4.0, 0.0]])
        self.assertEqual(r["ids"], [])


if __name__ == "__main__":
    unittest.main()
