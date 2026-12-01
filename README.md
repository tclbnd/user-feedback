# qpegkit

Frame check for Q-Team QPEG (`.qpeg`) 8-bit video streams. `qpeginfo.py`
decodes intra and inter frames onto an 8-bit picture, maps through the
256-colour palette, and prints one JSON summary per file.

## File layout

| bytes | content |
|---|---|
| 8 | `QPEGSEQ0` |
| 2 + 2 | width, height (`u16` little-endian) |
| 2 | frame count (`u16` little-endian) |
| 768 | 256 RGB palette triples |
| | for each frame its size (`u32` little-endian) and raw QPEG packet |

Each QPEG packet starts with 4 bytes, a 128-byte colour table `ctable`,
1 reserved byte, 1 `delta` byte (`0x10` for intra, otherwise inter), and the
coded payload.

## Output

| field | meaning |
|---|---|
| `width`, `height` | header values |
| `frames` | one object per packet: `ok`, `kind` (`"intra"`, `"inter"`, or `null`), and `crc32` of RGB24 bytes (rows top to bottom), lower-case hex |

A file whose header or framing cannot be read gets an `error` entry instead.

## Layout

- `qpegkit/qpeg.py` – intra and inter frame decoder
- `qpeginfo.py` – command line

## Running

    python3 qpeginfo.py examples/keyframe.qpeg examples/motion.qpeg
    python3 -m unittest discover -s tests
