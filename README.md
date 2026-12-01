# miffkit

Decoder for ImageMagick MIFF (`.miff`) raster images supporting `DirectClass`
and `PseudoClass`, `sRGB`/`Gray`/`CMYK` colorspaces, `8`/`16`-bit depths,
`matte` alpha channels, `None` and `RLE` compression, `{...}` header comments,
and concatenated multi-scene sequences. `miffinfo.py` decodes each scene to
`RGBA32` and prints one JSON summary per file.

## Output

| field | meaning |
|---|---|
| `width`, `height`, `scene_count` | scene-0 dimensions and total scene count |
| `scenes` | list of scene dicts (`width`, `height`, `class`, `colorspace`, `depth`, `matte`, `compression`, `pixels`, `first_row`, `picture_crc32`) |
| `pixels`, `first_row`, `picture_crc32` | scene-0 pixel count, up to 8 leading `[R, G, B, A]` pixels, and CRC-32 of row-major 8-bit `RGBA32` bytes (`16`-bit channels scaled via `>> 8`) |

## Layout

- `miffkit/miff.py` – MIFF text header, palette, RLE, colorspace, and multi-scene decoder
- `miffinfo.py` – command line

## Running

    python3 -B miffinfo.py examples/direct_rgb.miff examples/rle_pseudo_multi.miff
    python3 -m unittest discover -s tests
