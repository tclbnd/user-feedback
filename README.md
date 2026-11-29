# frapskit

Frame check for Fraps FPS1 (`.fraps`) game capture streams covering versions 0
through 5 (reordered YUV 4:2:0, upside-down BGR24 and PAL8, and Huffman-coded
YUV 4:2:0 / pseudo-YUV RGB24). `frapsinfo.py` decodes each frame and prints one
JSON summary per file.

## File layout

| bytes | content |
|---|---|
| 8 | `FRAPS000` |
| 2 + 2 | width, height (`u16` little-endian, non-zero) |
| 2 | frame count (`u16` little-endian) |
| | for each frame its size (`u32` little-endian) and raw Fraps packet |

## Output

| field | meaning |
|---|---|
| `width`, `height` | header values |
| `frames` | one object per packet: `ok`, `emitted` (`false` for skip/repeat frames), `version`, `fmt` (`"yuv420"`, `"bgr24"`, `"pal8"`, or `null`), and `crc32` |

## Layout

- `frapskit/fraps.py` – Fraps v0-v5 header, Huffman, and plane decoder
- `frapsinfo.py` – command line

## Running

    python3 frapsinfo.py examples/game_v2.fraps examples/game_v5.fraps
    python3 -m unittest discover -s tests
