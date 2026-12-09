import json
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
BIN = ROOT / "chunkstream"

# Keep temp files inside the workspace so restricted sandboxes that block
# the system temp directory still work.
_WORK_TMP = ROOT.parent / "tmp"
_WORK_TMP.mkdir(parents=True, exist_ok=True)
tempfile.tempdir = str(_WORK_TMP)


def make_chunked(payload: bytes) -> bytes:
    return f"{len(payload):x}\r\n".encode("ascii") + payload + b"\r\n0\r\n\r\n"


class TestBasic(unittest.TestCase):
    def test_simple_sse_single_chunk(self):
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "basic.http"
            body = b"event: ping\r\nid: 1\r\ndata: hello\r\n\r\n"
            p.write_bytes(make_chunked(body))
            proc = subprocess.run([str(BIN), "--chunk-spec", "4096", str(p)], capture_output=True, text=True)
            self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
            lines = [json.loads(l) for l in proc.stdout.strip().splitlines()]
            self.assertEqual(len(lines), 1)
            self.assertEqual(lines[0], {"type": "sse", "event": "ping", "id": "1", "data": "hello"})


if __name__ == "__main__":
    unittest.main()
