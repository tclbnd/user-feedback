# utvkit

UtVideo lossless video decoder supporting `ULRG` (RGB24), `ULY0` (YUV420P),
`ULY2` (YUV422P), and `ULY4` (YUV444P). `utvinfo.py` decodes `UTVF` frame
streams and prints one JSON summary per file.

## File layout

| bytes | content |
|---|---|
| 4 | `UTVF` |
| 4 | FourCC (`ULRG`, `ULY0`, `ULY2`, or `ULY4`) |
| 2 + 2 | `width`, `height` (`u16` little-endian) |
| 4 | `flags` (`u32` little-endian; UtVideo extradata flags encoding slice count and interlaced bit) |
| 4 | `frame_count` (`u32` little-endian) |
| | for each frame: `size` (`u32` little-endian) + native UtVideo frame packet |

## Output

| field | meaning |
|---|---|
| `fourcc`, `width`, `height`, `slices`, `interlaced` | parsed stream attributes |
| `frames` | per-frame objects: `index`, `ok`, `crc32` (interleaved `RGB24` for `ULRG`, concatenated `Y + U + V` planes for `ULY0`/`ULY2`/`ULY4`), and `error` when `ok` is `false` |

## Layout

- `utvkit/utv.py` – UtVideo Huffman, slice, prediction, and color-space decoder
- `utvinfo.py` – command line

## Running

    python3 -B utvinfo.py examples/ulrg_median.utvf examples/uly0_interlaced.utvf
    python3 -m unittest discover -s tests
