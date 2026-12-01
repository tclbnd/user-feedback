# g722kit

ITU-T G.722 dual-subband wideband speech decoder (`64000`, `56000`, and `48000` bps) conforming to the ITU-T G.722 specification and FFmpeg `libavcodec/g722.c`, `g722dec.c`, and `g722dsp.c`.

## Container Format (`.g722`)

16-byte little-endian header:

| Offset | Size | Type | Field |
|---|---|---|---|
| 0 | 8 | bytes | Magic `b"G722STRM"` |
| 8 | 2 | `u16` | `sample_rate` (Hz, must be `16000`) |
| 10 | 1 | `u8` | `bits_per_codeword` (`8` = 64 kbps, `7` = 56 kbps, `6` = 48 kbps) |
| 11 | 1 | `u8` | `flags` (reserved, must be `0`) |
| 12 | 4 | `u32` | `packet_count` (number of packets following the header) |

Each packet starts with a little-endian `u32` byte length `pkt_size` followed by `pkt_size` raw G.722 codeword bytes, with no trailing bytes after the final packet. Each codeword byte yields 2 signed 16-bit mono PCM samples at 16000 Hz. Decoder band predictor states, quantizer scale factors, and the 24-tap QMF synthesis delay line persist continuously across all packets (including empty packets).

## Output

`g722kit.g722.parse(data: bytes) -> dict` returns:

| Field | Description |
|---|---|
| `sample_rate` | Sample rate in Hz (`16000`) |
| `bits_per_codeword` | Active codeword width (`6`, `7`, or `8`) |
| `bitrate` | Nominal bitrate in bits per second (`bits_per_codeword * 8000`) |
| `packets` | Number of packets declared in the container |
| `samples` | Total decoded 16-bit mono PCM samples |
| `duration` | Audio duration in seconds rounded to 6 decimals |
| `peak` | Maximum absolute decoded 16-bit PCM sample value (`0` if empty) |
| `first_samples` | First up to 8 decoded signed 16-bit PCM samples |
| `crc32` | Lowercase 8-digit hex CRC-32 of little-endian `int16` PCM output |

Invalid headers, sample rates other than `16000`, unsupported codeword bit widths, non-zero flags, truncated packets, or trailing bytes raise `G722Error`.

## Layout

- `g722kit/tables.py` — ITU-T G.722 inverse quantization, log-step, and QMF tables
- `g722kit/g722.py` — `G722STRM` container parser and G.722 dual-subband QMF decoder
- `g722info.py` — CLI entry point printing JSON
- `examples/` — sample `.g722` speech streams
- `tests/` — unit tests

## Running

```
python3 g722info.py examples/speech_64k.g722 examples/speech_48k.g722
python3 -m unittest discover -s tests
```
