import unittest

from hpackgw import decode_session


class TestHpackSmoke(unittest.TestCase):
    def test_static_indexed_request(self):
        res = decode_session({
            "name": "smoke_static",
            "frames": [{"hex": "828784"}],
        })
        self.assertTrue(res["valid"])
        self.assertEqual(
            res["frames"][0]["headers"],
            [[":method", "GET"], [":scheme", "https"], [":path", "/"]],
        )

    def test_literal_without_indexing(self):
        res = decode_session({
            "name": "smoke_literal",
            "frames": [{"hex": "04042f617069"}],
        })
        self.assertTrue(res["valid"])
        self.assertEqual(res["frames"][0]["headers"], [[":path", "/api"]])
        self.assertEqual(res["dynamic_table_size"], 0)


if __name__ == "__main__":
    unittest.main()
