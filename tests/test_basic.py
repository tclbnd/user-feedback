import json
from pathlib import Path
import subprocess
import tempfile
import unittest


BINARY = Path(__file__).resolve().parents[1] / "pikevm"


def invoke(binary, payload):
    with tempfile.TemporaryDirectory() as folder:
        path = Path(folder) / "case.txt"
        path.write_bytes(payload)
        return subprocess.run(
            [str(binary), "run", str(path)], capture_output=True, text=True, timeout=8
        )


def records(pattern, *chunks):
    lines = [f"P {pattern.hex()}", *(f"F {chunk.hex()}" for chunk in chunks), "E"]
    return ("\n".join(lines) + "\n").encode("ascii")


class BasicTests(unittest.TestCase):
    def test_search_and_absent(self):
        result = invoke(BINARY, records(b"(ab|xy)c", b"zxyc") + records(b"ab", b"a"))
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(list(map(json.loads, result.stdout.splitlines())), [[[1, 4], [1, 3]], None])

    def test_anchors_and_class(self):
        result = invoke(BINARY, records(rb"^([A-Z]+)\d{2}$", b"CAT09"))
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout), [[0, 5], [0, 3]])

    def test_unset_group_and_empty_input(self):
        result = invoke(BINARY, records(b"^(a)?()$", b""))
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout), [[0, 0], [-1, -1], [0, 0]])


if __name__ == "__main__":
    unittest.main()
