# vmnckit

Frame check for VMware Screen Codec (`VMNC`) capture streams packed as `.vmnc`
files. `vmncinfo.py` decodes each frame's raw, Hextile, initialization and
cursor chunks onto a persistent picture and prints one JSON summary per file.

## File layout

| bytes | content |
|---|---|
| 8 | `VMNCSEQ` and a NUL |
| 2 + 2 | width, height (`u16` little-endian) |
| 1 + 1 | bits per pixel (`8`, `16`, or `32`) and reserved byte |
| 2 | frame count (`u16` little-endian) |
| 768 | present only for 8-bit streams: 256 RGB triples |
| | for each frame its size (`u32` little-endian) and VMNC frame packet |

## Output

| field | meaning |
|---|---|
| `width`, `height`, `bpp` | stream header fields |
| `frames` | one object per packet: `ok`, and `crc32` of the picture as RGB24 bytes (rows top to bottom), lower-case hex; invalid packets report `ok` false and `crc32` null |

A file whose header or framing cannot be read gets an `error` entry instead.

## Layout

- `vmnckit/vmnc.py` – VMNC chunk, Hextile and cursor decoder
- `vmncinfo.py` – command line

## Running

    python3 vmncinfo.py examples/desktop.vmnc examples/cursor16.vmnc
    python3 -m unittest discover -s tests
