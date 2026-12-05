import unittest
from tokalign import run_scenario


class BasicTokAlignTests(unittest.TestCase):
    def test_ascii_wordpiece_and_bio(self):
        vocab = ["hello", "play", "##ing", "world"]
        ops = [
            {"op": "tokenize", "text": "hello playing world"},
            {"op": "align_entities", "text": "hello playing world", "entities": [{"start": 6, "end": 13, "label": "ACT"}], "scheme": "BIO"},
        ]
        res = run_scenario(vocab, "##", "[UNK]", ops)
        self.assertEqual([t["token"] for t in res[0]["tokens"]], ["hello", "play", "##ing", "world"])
        self.assertEqual(res[1]["tags"], ["O", "B-ACT", "I-ACT", "O"])

    def test_basic_decode_bio(self):
        ops = [{"op": "decode_tags", "text": "New York", "offsets": [[0, 3], [4, 8]], "tags": ["B-LOC", "I-LOC"], "scheme": "BIO"}]
        res = run_scenario(["new"], "##", "[UNK]", ops)
        self.assertEqual(res[0]["entities"], [{"start": 0, "end": 8, "label": "LOC", "text": "New York"}])


if __name__ == "__main__":
    unittest.main()
