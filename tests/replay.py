"""Generate and time a 32 MiB gateway capture with deltas, artifacts and RPC traffic."""
import json
import os
from pathlib import Path
import subprocess
import tempfile

from inputs import delta, message, packet


MIB = 1024 * 1024


def create_capture(path):
    grid = [
        (3, delta("Rendering entry: " + "progress " * 88)),
        (41, delta("The worker received " + "content " * 102)),
        (17, delta('<artifact id="build.1" kind="log">' + "step done " * 76 + "</artifact>")),
        (3, delta("Current response includes " + "source " * 113)),
        (41, message(type="rpc", method="append", params={"log": "line " * 154, "ok": True})),
    ]
    group = b"".join(packet(channel, body) for channel, body in grid)
    end = b"".join(packet(channel, fin=True) for channel in (3, 17, 41))
    groups = (32 * MIB - len(end) - 160) // len(group)
    with path.open("wb") as target:
        for _ in range(groups):
            target.write(group)
        remaining = 32 * MIB - target.tell() - len(end)
        padding = 0
        while remaining:
            size = remaining if remaining <= 990 else min(900, remaining - 160)
            overhead = len(packet(3, delta("x" * 600))) - 600
            target.write(packet(3, delta("x" * (size - overhead))))
            remaining -= size
            padding += 1
        target.write(end)
    return groups, padding


def main():
    with tempfile.TemporaryDirectory(dir=os.environ.get("TMPDIR", ".")) as folder:
        path = Path(folder) / "capture.mc"
        groups, padding = create_capture(path)
        result = subprocess.run(
            ["./ndmcp", "--stats", str(path)], stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE, check=True, timeout=40,
        )
    stats = json.loads(result.stderr)
    assert stats["input_bytes"] == 32 * MIB and stats["errors"] == 0, stats
    assert stats["packets"] == 5 * groups + padding + 3, stats
    assert stats["frames"] == 5 * groups + padding, stats
    assert (stats["text"], stats["artifact"], stats["rpc"], stats["eof"]) == (
        3 * groups + padding, groups, groups, 3,
    ), stats
    stats["mb_s"] = round(32 / stats["seconds"], 2)
    stats["rss_mib"] = round(stats["max_rss"] / MIB, 2)
    print(json.dumps(stats))


if __name__ == "__main__":
    main()
