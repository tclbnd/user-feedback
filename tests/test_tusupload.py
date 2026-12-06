import json
import unittest
from pathlib import Path

from tusupload import CaseError, evaluate_case

FIXTURES = Path(__file__).resolve().parent.parent / "fixtures"


def load(name):
    return evaluate_case(json.loads((FIXTURES / name).read_text(encoding="utf-8")))


class BasicUploadTest(unittest.TestCase):
    def test_basic_fixture(self):
        rep = load("basic_tusupload.json")
        self.assertEqual([r["status"] for r in rep["responses"]], [201, 200, 204, 409, 204, 404, 412, 200])
        self.assertEqual(rep["responses"][0]["location"], "/files/1")
        self.assertEqual(rep["responses"][4]["offset"], 11)
        self.assertEqual(rep["uploads"], [{"id": "/files/1", "offset": 11, "length": 11, "data": "hello world",
                                           "concat": None, "metadata": {}}])

    def test_offset_mismatch_keeps_data(self):
        head = {"Tus-Resumable": "1.0.0"}
        patch = dict(head, **{"Content-Type": "application/offset+octet-stream", "Upload-Offset": "2"})
        rep = evaluate_case({"name": "t", "requests": [
            {"at": 0, "method": "POST", "path": "/files", "headers": dict(head, **{"Upload-Length": "4"})},
            {"at": 1, "method": "PATCH", "path": "/files/1", "headers": patch, "body": "ab"}]})
        self.assertEqual(rep["responses"][1]["status"], 409)
        self.assertEqual(rep["uploads"][0]["offset"], 0)

    def test_missing_requests(self):
        with self.assertRaises(CaseError):
            evaluate_case({"name": "t", "requests": []})


if __name__ == "__main__":
    unittest.main()
