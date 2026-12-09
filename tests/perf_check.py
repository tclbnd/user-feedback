#!/usr/bin/env python3
import json
import resource
import struct
import subprocess
import sys
import time
import zlib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TMP_DIR = Path("/private/tmp/zq-single-pilot-iig7zsnc/N65/tmp")
TMP_DIR.mkdir(parents=True, exist_ok=True)
CAPTURE = TMP_DIR / "dnswire-perf-32m.dnsw"

PACKET = bytes([
    0x12, 0x34, 0x81, 0x80, 0x00, 0x01, 0x00, 0x01,
    0x00, 0x00, 0x00, 0x01,
    0x03, ord('w'), ord('w'), ord('w'),
    0x07, ord('e'), ord('x'), ord('a'), ord('m'), ord('p'), ord('l'), ord('e'),
    0x03, ord('c'), ord('o'), ord('m'), 0x00,
    0x00, 0x01, 0x00, 0x01,
    0xC0, 0x0C,
    0x00, 0x01, 0x00, 0x01, 0x00, 0x00, 0x00, 0x3C,
    0x00, 0x04, 0x5D, 0xB8, 0xD8, 0x22,
    0x00,
    0x00, 0x29, 0x04, 0xD0, 0x00, 0x00, 0x00, 0x00,
    0x00, 0x04,
    0x00, 0x0A, 0x00, 0x00
])
PACKET_COUNT = 32 * 1024 * 1024 // len(PACKET)
RAW_BYTES = PACKET_COUNT * len(PACKET)


def build_capture():
    if CAPTURE.exists() and CAPTURE.stat().st_size > 40_000_000:
        return
    crc = zlib.crc32(PACKET) & 0xFFFFFFFF
    frame = struct.pack("<HHII", 0, len(PACKET), 1, crc) + PACKET
    with CAPTURE.open("wb") as f:
        f.write(struct.pack("<8sII", b"DNSW01\x00\x00", PACKET_COUNT, 0))
        # Large buffered writes keep generation independent of parser speed.
        block = frame * 4096
        for _ in range(PACKET_COUNT // 4096):
            f.write(block)
        tail = frame * (PACKET_COUNT % 4096)
        f.write(tail)


def run_decode_once():
    before = resource.getrusage(resource.RUSAGE_CHILDREN).ru_maxrss
    start = time.perf_counter()
    r = subprocess.run([str(ROOT / "dnswire"), "decode", str(CAPTURE)],
                       capture_output=True, text=True, timeout=30)
    elapsed = time.perf_counter() - start
    after = resource.getrusage(resource.RUSAGE_CHILDREN).ru_maxrss
    if r.returncode != 0:
        print(r.stdout)
        print(r.stderr, file=sys.stderr)
        raise SystemExit(f"decode failed rc={r.returncode}")
    payload = json.loads(r.stdout)
    if not payload.get("ok"):
        raise SystemExit(f"decoder rejected performance corpus: {payload}")
    if payload["packets"] != PACKET_COUNT or payload["records"] != 2 * PACKET_COUNT:
        raise SystemExit(f"unexpected counts: {payload}")
    # Darwin reports ru_maxrss in bytes; Linux reports KiB.
    rss_bytes = after if sys.platform == "darwin" else after * 1024
    return elapsed, RAW_BYTES / (1024 * 1024) / elapsed, rss_bytes, payload


def main():
    build_capture()
    results = []
    for i in range(3):
        elapsed, mib_s, rss, payload = run_decode_once()
        results.append((elapsed, mib_s, rss))
        print(f"run={i+1} seconds={elapsed:.4f} mib_per_sec={mib_s:.2f} "
              f"child_max_rss_mib={rss / (1024*1024):.2f} digest={payload['digest']}")
    best = max(x[1] for x in results)
    max_rss = max(x[2] for x in results)
    print(f"BEST mib_per_sec={best:.2f} LIMIT=150.0")
    print(f"MAX_RSS_MiB={max_rss / (1024*1024):.2f} LIMIT=16.0")
    if best < 150.0:
        raise SystemExit("throughput requirement not met")
    if max_rss > 16 * 1024 * 1024:
        raise SystemExit("memory requirement not met")

    bench = subprocess.run([str(ROOT / "dnswire"), "bench"],
                            capture_output=True, text=True, timeout=30, check=True)
    bp = json.loads(bench.stdout)
    print(f"bench mib_per_sec={bp['mib_per_sec']:.2f} packets={bp['packets']}")
    if bp["mib_per_sec"] < 150.0:
        raise SystemExit("bench throughput requirement not met")


if __name__ == "__main__":
    main()
