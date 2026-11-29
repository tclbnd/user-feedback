# dcmkit

Decoder for uncompressed DICOM Part 10 (`.dcm`) medical images supporting
Explicit VR Little-Endian (`1.2.840.10008.1.2.1`), Implicit VR Little-Endian
(`1.2.840.10008.1.2`), and Explicit VR Big-Endian (`1.2.840.10008.1.2.2`),
nested `SQ` sequences, 8/16-bit unsigned/signed pixels, Rescale Slope/Intercept,
DICOM PS3.3 linear VOI Window Center/Width, `MONOCHROME1`/`MONOCHROME2`, and
interleaved/planar `RGB`. `dcminfo.py` renders pixels to `RGB24` and prints one
JSON summary per file.

## Output

| field | meaning |
|---|---|
| `width`, `height`, `transfer_syntax`, `photometric`, `bits_allocated`, `bits_stored`, `signed`, `sequences` | parsed DICOM image metadata and top-level skipped `SQ` count |
| `pixels` | `width * height` |
| `first_row` | up to 8 leading `[R, G, B]` pixels from row 0 |
| `picture_crc32` | lower-case 8-hex-digit CRC-32 of row-major `RGB24` bytes (when WindowCenter/Width are omitted on monochrome images, scale linearly over full `BitsStored` modality range) |

## Layout

- `dcmkit/dcm.py` – DICOM Part 10 tag, VR, SQ, rescale, VOI window, and pixel decoder
- `dcminfo.py` – command line

## Running

    python3 -B dcminfo.py examples/ct_window_le.dcm examples/rgb_planar_be.dcm
    python3 -m unittest discover -s tests
