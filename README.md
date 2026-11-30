# sbprokit

Creative Sound Blaster Pro 2-bit / 2.6-bit (3-bit) / 4-bit ADPCM (`ADPCM_SBPRO_2`, `ADPCM_SBPRO_3`, `ADPCM_SBPRO_4`) audio decoder.

## Container Framing (`.sbpro`)

16-byte little-endian header:

| Offset | Size | Type | Field |
|---|---|---|---|
| 0 | 8 | bytes | Magic `b"SBPRO000"` |
| 8 | 2 | `u16` | `sample_rate` (Hz, must be `> 0`) |
| 10 | 1 | `u8` | `channels` (`1` mono or `2` stereo) |
| 11 | 1 | `u8` | `bits` (`2`, `3`, or `4`; 3-bit mode supports mono only, `channels == 1`) |
| 12 | 4 | `u32` | `packet_count` (number of packets following the header) |

Each packet begins with a little-endian `u32` byte length `pkt_size` followed by `pkt_size` raw Sound Blaster Pro ADPCM bytes (no trailing bytes after the last packet). The first non-empty packet begins with one raw unsigned 8-bit reference sample per channel (left then right for stereo), which initializes each channel's predictor and is emitted as the first decoded sample per channel; all remaining compressed bytes and subsequent packets continue per-channel decoder state according to the FFmpeg `AV_CODEC_ID_ADPCM_SBPRO_2` / `ADPCM_SBPRO_3` / `ADPCM_SBPRO_4` specification.

## Output

`sbprokit.sbpro.parse(data: bytes) -> dict` returns:

| Field | Description |
|---|---|
| `channels` | Channel count (`1` or `2`) |
| `bits` | Bit width (`2`, `3`, or `4`) |
| `sample_rate` | Sample rate in Hz |
| `packets` | Number of packets declared in the container |
| `samples` | Total decoded PCM samples per channel |
| `duration` | Audio duration in seconds rounded to 6 decimals |
| `peak` | Maximum absolute decoded 16-bit PCM sample value (`0` if empty) |
| `first_samples` | First up to 8 interleaved signed 16-bit PCM samples (`[L0, R0, ...]` for stereo) |
| `crc32` | Lowercase 8-digit hex CRC-32 of interleaved little-endian `int16` PCM output |

Invalid headers, zero sample rate, unsupported channel or bit-width combinations (including 3-bit stereo), insufficient bytes for the initial reference sample, truncated packets, or trailing bytes raise `SbProError`.

## Layout

- `sbprokit/sbpro.py` — `SBPRO000` container parser and Sound Blaster Pro ADPCM decoder
- `sbproinfo.py` — CLI entry point printing JSON
- `examples/` — sample `.sbpro` audio streams
- `tests/` — unit tests

## Running

```
python3 sbproinfo.py examples/sbpro_4bit_mono.sbpro examples/sbpro_2bit_stereo.sbpro
python3 -m unittest discover -s tests
```
