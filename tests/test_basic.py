import json
from pathlib import Path
import struct
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
BIN = ROOT / "rpcstream"


def frame(stream, kind, flags=0, body=b""):
    return struct.pack(">HBBI", stream, kind, flags, len(body)) + body


def invoke(binary=BIN, *args, data=None, env=None):
    return subprocess.run(
        [str(binary), *map(str, args)], cwd=ROOT, input=data,
        capture_output=True, timeout=10, env=env,
    )


def events(result):
    return [json.loads(line) for line in result.stdout.splitlines()]


class BasicTests(unittest.TestCase):
    def test_text_and_think(self):
        sample = '你好<think>🚀</think>尾声\n"'.encode()
        result = invoke(BIN, "-", data=frame(7, 1, 1, sample) + frame(7, 3))
        self.assertEqual((result.returncode, result.stderr), (0, b""))
        self.assertEqual(events(result), [
            {"stream": 7, "type": "text", "content": "你好"},
            {"stream": 7, "type": "think", "content": "🚀"},
            {"stream": 7, "type": "text", "content": '尾声\n"'},
            {"stream": 7, "type": "eof"},
        ])

    def test_rpc_and_stats(self):
        message = b'{"jsonrpc":"2.0","method":"ping","params":null}'
        sample = frame(21, 2, 1, message) + frame(21, 3)
        with tempfile.TemporaryDirectory() as folder:
            filename = Path(folder) / "request.mux"
            filename.write_bytes(sample)
            result = invoke(BIN, "--stats", filename)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(events(result), [
            {"stream": 21, "type": "rpc", "method": "ping",
             "params_hash": "5b9bc4ba528108e4"},
            {"stream": 21, "type": "eof"},
        ])
        stats = json.loads(result.stderr)
        self.assertGreaterEqual(stats.pop("seconds"), 0)
        self.assertGreater(stats.pop("max_rss"), 0)
        self.assertEqual(stats, {
            "input_bytes": len(sample), "frames": 2, "events": 2,
            "text": 0, "think": 0, "rpc": 1, "eof": 1,
        })

    def test_truncated_frame(self):
        result = invoke(data=frame(258, 1, 1, b"abc")[:-1])
        self.assertEqual((result.returncode, result.stderr), (1, b""))
        self.assertEqual(events(result), [
            {"stream": 258, "type": "error", "code": "TRUNCATED_FRAME"},
        ])

    def test_generator_is_deterministic(self):
        with tempfile.TemporaryDirectory() as folder:
            paths = [Path(folder) / f"{i}.mux" for i in range(3)]
            for filename, seed in zip(paths, [42, 42, 43]):
                result = invoke(BIN, "gen", filename, 1, seed)
                self.assertEqual((result.returncode, result.stdout, result.stderr), (0, b"", b""))
            self.assertGreaterEqual(paths[0].stat().st_size, 1024 * 1024)
            self.assertEqual(paths[0].read_bytes(), paths[1].read_bytes())
            self.assertNotEqual(paths[0].read_bytes(), paths[2].read_bytes())


if __name__ == "__main__":
    unittest.main()
