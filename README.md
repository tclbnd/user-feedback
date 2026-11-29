# gsmkit

Decoder check for ETSI GSM 06.10 and Microsoft WAV GSM (`.gsm`) full-rate
speech streams. `gsminfo.py` decodes each frame into mono signed 16-bit PCM
(`160` samples per standard 33-byte frame, `320` samples per MS-GSM 41..65-byte
double frame) and prints one JSON summary per file.

## File layout

| bytes | content |
|---|---|
| 8 | `GSM0610A` |
| 1 | `ms_mode` (`0` = standard 33-byte BE GSM, `1` = MS-GSM LE double frame) |
| 1 | `block_align` (`0` for default `33`/`65`, or `41..65` step 3 in MS mode) |
| 2 | sample rate (`u16` little-endian, non-zero, typically `8000`) |
| 4 | packet count (`u32` little-endian) |
| | for each packet its length (`u32` little-endian) and raw GSM bytes |

Filter and LAR memory carry across packets.

## Output

| field | meaning |
|---|---|
| `ms_mode`, `block_align`, `rate`, `samples`, `peak` | stream metadata and peak `abs(sample)` |
| `head`, `tail` | first 8 and last 4 signed 16-bit PCM samples |
| `crc32` | lower-case hex CRC-32 of little-endian `int16` PCM bytes |

## Layout

- `gsmkit/tables.py` – GSM 06.10 quantization and APCM bit allocation tables
- `gsmkit/gsm.py` – GSM 06.10 / MS-GSM decoder
- `gsminfo.py` – command line

## Running

    python3 gsminfo.py examples/voice_std.gsm examples/voice_ms.gsm
    python3 -m unittest discover -s tests
