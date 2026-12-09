"""Replay the standard 32 MiB sample through the file entry point."""
import json
from pathlib import Path
import struct
import subprocess
import tempfile

MIB = 1024 * 1024
MASK = (1 << 64) - 1
START = 0xCBF29CE484222325


def vint(value):
    encoded = bytearray()
    while value >= 128:
        encoded.append((value & 127) | 128)
        value >>= 7
    encoded.append(value)
    return bytes(encoded)


def key(field, wire):
    return vint((field << 3) | wire)


def number(field, value):
    return key(field, 0) + vint(value)


def blob(field, payload):
    return key(field, 2) + vint(len(payload)) + payload


def word(field, value, width):
    return key(field, 1 if width == 8 else 5) + value.to_bytes(width, "little")


def message(body):
    return struct.pack(">I", len(body)) + body


def frame(stream, body=b"", flags=0, reserved=0, magic=b"GW"):
    return struct.pack(">2sBBHI", magic, flags, reserved, stream, len(body)) + body


def normalized(data):
    return data.replace(b"\r\n", b"\n").replace(b"\r", b"\n")


def digest(data):
    value = START
    for byte in data:
        value = ((value ^ byte) * 0x100000001B3) & MASK
    return value


def words(values):
    return b"".join(struct.pack("<Q", value & MASK) for value in values)


def summary(stream, messages, text=b"", values=(), cites=()):
    text = normalized(text)
    pairs = (item for ref, body in cites for item in (digest(ref), digest(normalized(body))))
    return {
        "type": "stream", "stream": stream, "messages": messages, "values": len(values),
        "text_bytes": len(text), "cites": len(cites), "text_hash": f"{digest(text):016x}",
        "cite_hash": f"{digest(words(pairs)):016x}", "value_hash": f"{digest(words(values)):016x}",
    }


def pack_fields(values):
    return blob(7, b"".join(map(vint, values)))


def replay_group(variant):
    """Five messages totaling 4 KiB on the wire."""
    stream = 17 + variant * 211
    reference = f"doc:{variant}".encode()
    lead = (f"step {variant:02d} decoded tokens and retrieval context ".encode() * 16)[:678]
    values, citing, text, packets = [], [], [], []
    for step in range(5):
        body = b" (" + b"q" * (29 + step) + " 水".encode() + b")\r\n"
        trailer = b" continuation\n"
        field = lead + b'<cite ref="' + reference + b'">' + body + b"</cite>" + trailer
        index = 65535 + variant + step
        packed = (step, 127, 128, 50000 + variant)
        clock = (1 << 40) + step
        nested = word(4, clock, 8) + blob(2, b"ok\n")
        packet = (number(1, index) + blob(2, field) + pack_fields(packed) +
                  blob(8, nested) + number(3, step * 2 + 1))
        packets.append(packet)
        text.append(lead + body + trailer + b"ok\n")
        values.extend((index, *packed, clock, -step - 1))
        citing.append((reference, body))
    gap = 4096 - sum(14 + len(packet) for packet in packets)
    padding = next(blob(6, b"\xff\x00" * (n // 2) + b"\xff" * (n % 2))
                   for n in range(gap + 1) if n + 1 + len(vint(n)) == gap)
    packets[-1] += padding
    result = b"".join(frame(stream, message(packet), 2 | int(i == 4))
                      for i, packet in enumerate(packets))
    assert len(result) == 4096 and max(map(len, packets)) <= 1024
    return result, summary(stream, 5, b"".join(text), values, citing)


def build_replay(path):
    groups = [replay_group(variant) for variant in range(32)]
    rounds = 32 * MIB // (len(groups) * 4096)
    with path.open("wb") as out:
        batch = b"".join(group for group, _ in groups)
        for _ in range(rounds):
            out.write(batch)
    return [event for _, event in groups] * rounds


def main():
    with tempfile.TemporaryDirectory() as temporary:
        path = Path(temporary) / "standard.gw"
        expected = build_replay(path)
        result = subprocess.run(["./grpcwire", "--stats", path], capture_output=True, timeout=30)
        if result.returncode:
            raise SystemExit(result.stderr.decode(errors="replace") or result.returncode)
        actual = [json.loads(line) for line in result.stdout.splitlines()]
        if actual != expected:
            raise SystemExit("replay summaries differ")
        stats = json.loads(result.stderr)
        stats["mib_s"] = round(stats["input_bytes"] / MIB / stats["seconds"], 2)
        stats["rss_mib"] = round(stats["max_rss"] / MIB, 2)
        print(json.dumps(stats))


if __name__ == "__main__":
    main()
