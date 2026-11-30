# swfadpcmkit

Adobe Flash SWF variable-width IMA ADPCM (`ADPCM_SWF`, 2/3/4/5-bit) audio decoder.

## Container Framing (`.swfa`)

16-byte little-endian header:

| Offset | Size | Type | Field |
|---|---|---|---|
| 0 | 8 | bytes | Magic `b"SWFADPCM"` |
| 8 | 2 | `u16` | `sample_rate` (Hz, must be `> 0`) |
| 10 | 1 | `u8` | `channels` (`1` mono or `2` stereo) |
| 11 | 1 | `u8` | `flags` (reserved, must be `0`) |
| 12 | 4 | `u32` | `payload_size` (byte length of raw SWF ADPCM bitstream; must equal `file_size - 16`) |

The payload is a raw Adobe Flash SWF ADPCM bitstream (MSB-first bit order) conforming to the FFmpeg `AV_CODEC_ID_ADPCM_SWF` specification, beginning with the 2-bit code-width selector followed by one or more ADPCM blocks (each block carries an initial per-channel state header and up to 4095 delta sample frames, with the final block naturally truncated when remaining bits are exhausted).

## Output

`swfadpcmkit.swfadpcm.parse(data: bytes) -> dict` returns:

| Field | Description |
|---|---|
| `channels` | Channel count (`1` or `2`) |
| `sample_rate` | Sample rate in Hz |
| `code_bits` | ADPCM sample code width (`2`, `3`, `4`, or `5`) |
| `blocks` | Number of decoded SWF ADPCM blocks |
| `samples` | Total decoded PCM samples per channel |
| `duration` | Audio duration in seconds rounded to 6 decimals |
| `peak` | Maximum absolute decoded 16-bit PCM sample value (`0` if empty) |
| `first_samples` | First up to 8 interleaved signed 16-bit PCM samples (`[L0, R0, ...]` for stereo) |
| `crc32` | Lowercase 8-digit hex CRC-32 of interleaved little-endian `int16` PCM output |

Invalid headers, non-zero flags, invalid channel counts or sample rates, mismatched or truncated payloads, trailing bytes after `payload_size`, or payloads too short to contain even one block header raise `SwfAdpcmError`.

## Layout

- `swfadpcmkit/swfadpcm.py` — `SWFADPCM` container reader and Adobe SWF ADPCM decoder
- `swfadpcminfo.py` — CLI entry point printing JSON
- `examples/` — sample `.swfa` audio streams
- `tests/` — unit tests

## Running

```
python3 swfadpcminfo.py examples/swf_4bit_mono.swfa examples/swf_3bit_stereo.swfa
python3 -m unittest discover -s tests
```
