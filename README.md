# ccittkit

ITU-T T.4 (Group 3 1D/2D) and T.6 (Group 4 2D MMR) bilevel fax image decoder.
`ccittinfo.py` decodes `FAXC` streams into 8-bit grayscale (`0`/`255`) images
and prints one JSON summary per file.

## File layout

| bytes | content |
|---|---|
| 4 | `FAXC` |
| 2 + 2 | `width`, `height` (`u16` big-endian) |
| 1 | `mode`: `1 = G3_1D`, `2 = G3_2D`, `3 = G4_2D` |
| 1 | `flags`: bit0 `lsb_first`, bit1 `white_is_zero` (inverts output `0`/`255`), bit2 `byte_aligned_eol` |
| 2 | `reserved` (`0`) |
| 4 | `payload_len` (`u32` big-endian) followed by compressed bitstream |

## Output

| field | meaning |
|---|---|
| `width`, `height`, `mode` | header dimensions and mode string (`"G3_1D"`, `"G3_2D"`, `"G4_2D"`) |
| `rows_decoded` | rows decoded before RTC / EOFB (any remaining rows up to `height` are padded with white) |
| `pixels` | `width * height` |
| `first_row` | up to 16 leading grayscale pixel values (`0` or `255`) from row 0 |
| `picture_crc32` | lower-case 8-hex-digit CRC-32 of the `width * height` 8-bit grayscale buffer (`255` white / `0` black unless `white_is_zero` is set) |

## Layout

- `ccittkit/tables.py` – ITU-T T.4/T.6 white/black Huffman and 2D mode tables
- `ccittkit/ccitt.py` – G3 1D/2D and G4 2D MMR decoder
- `ccittinfo.py` – command line

## Running

    python3 -B ccittinfo.py examples/g3_1d.faxc examples/g4_mmr.faxc
    python3 -m unittest discover -s tests
