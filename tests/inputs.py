import json
import struct
import subprocess


def packet(channel, data=b"", fin=False):
    return struct.pack(">2sBBHI", b"MC", fin, 0, channel, len(data)) + data


def frame(data):
    return f"Content-Length: {len(data)}\r\n\r\n".encode() + data


def message(**fields):
    return frame(json.dumps(fields, ensure_ascii=False, separators=(",", ":")).encode())


def delta(text):
    return message(type="delta", text=text)


def parse(data, *args, binary="./ndmcp", env=None):
    return subprocess.run([binary, *args], input=data, capture_output=True, env=env, timeout=30)


def lines(output):
    return [json.loads(line) for line in output.splitlines()]
