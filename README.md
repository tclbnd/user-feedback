# txdkit

RenderWare `TXD` (`.txd`) binary texture dictionary parser and uncompressed raster decoder conforming to the RenderWare PC (Direct3D 8/9) `TexDictionary` / `TextureNative` binary stream specification.

## Container Overview

Native little-endian RenderWare binary stream:

- 12-byte section headers (`section_type`, `section_size`, `rw_version`).
- Top-level `TexDictionary` (`0x0016`) containing a `Struct` (`0x0001`) with texture count, one or more `TextureNative` (`0x0015`) sections, and optional `Extension` (`0x0003`) sections.
- Each `TextureNative` `Struct` carries an 88-byte PC Direct3D header (`platform_id` `8`/`9`, texture/alpha names, RenderWare `raster_format` flags, dimensions, `depth`, `mipmap_count`), an optional 256-entry RGBA palette for `RASTER_PAL8`, and `mipmap_count` length-prefixed mipmap buffers.
- Supported raster formats decoded to RGBA32: `RASTER_8888` (`"8888"`), `RASTER_888` (`"888"`), `RASTER_565` (`"565"`), `RASTER_1555` (`"1555"`), and `RASTER_PAL8` (`"pal8"`).

## Output

`txdkit.txd.parse(data: bytes) -> dict` returns:

| Field | Description |
|---|---|
| `rw_version` | RenderWare library ID stamp (`u32`) from the top-level `TexDictionary` header |
| `texture_count` | Number of `TextureNative` entries in the dictionary |
| `textures` | List of metadata dicts (`name`, `alpha_name`, `platform_id`, `format`, `width`, `height`, `depth`, `mipmap_count`) for all textures in order |
| `width` | Width of the primary (index `0`) texture in pixels |
| `height` | Height of the primary texture in pixels |
| `format` | Raster format name of the primary texture (`"8888"`, `"888"`, `"565"`, `"1555"`, or `"pal8"`) |
| `pixels` | Total decoded pixels in level 0 of the primary texture (`width * height`) |
| `first_row` | First up to 8 pixels of row 0 of the primary texture as `[r, g, b, a]` lists |
| `picture_crc32` | Lowercase 8-digit hex CRC-32 of rendered `RGBA32` bytes for level 0 of the primary texture |

Invalid section headers, mismatched texture counts, empty dictionaries, unsupported platforms/formats/compression, mismatched bit depths, truncated palettes/mipmaps, or trailing bytes raise `TxdError`.

## Layout

- `txdkit/txd.py` — RenderWare TXD parser and raster decoder
- `txdinfo.py` — CLI entry point printing JSON
- `examples/` — sample `.txd` files
- `tests/` — unit tests

## Running

```
python3 txdinfo.py examples/single_8888.txd examples/multi_pal8.txd
python3 -m unittest discover -s tests
```
