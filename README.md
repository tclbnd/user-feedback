# ima4kit

Apple AIFF-C `ima4` (`ADPCM_IMA_QT`) 34-byte fixed-packet audio decoder.

## Container Framing (`.ima4`)

28-byte big-endian header:

| Offset | Size | Type | Field |
|---|---|---|---|
| 0 | 8 | bytes | Magic `b"IMA4QT00"` |
| 8 | 2 | `u16` | `channels` (`1` mono or `2` stereo) |
| 10 | 10 | `float80` | `sample_rate` (Apple 80-bit IEEE 754 extended precision float, big-endian, finite positive Hz) |
| 20 | 4 | `u32` | `packet_count` (number of 64-sample packet groups) |
| 24 | 4 | `u32` | `data_size` (payload bytes; must equal `packet_count * 34 * channels` and `28 + data_size == file size`) |

Each packet group stores one 34-byte `ADPCM_IMA_QT` packet per channel in channel order (`34B ch0` for mono; `34B ch0` followed by `34B ch1` for stereo), decoding 64 PCM samples per channel.

## Output

`ima4kit.ima4.parse(data: bytes) -> dict` returns:

| Field | Description |
|---|---|
| `channels` | Channel count (`1` or `2`) |
| `sample_rate` | Integer sample rate in Hz decoded from the 80-bit extended float |
| `packets` | Number of packet groups decoded |
| `samples` | Total decoded PCM samples per channel (`packets * 64`) |
| `duration` | Audio duration in seconds rounded to 6 decimals |
| `peak` | Maximum absolute decoded 16-bit PCM sample value (`0` if empty) |
| `first_samples` | First up to 8 interleaved signed 16-bit PCM samples (`[L0, R0, ...]` for stereo) |
| `crc32` | Lowercase 8-digit hex CRC-32 of interleaved little-endian `int16` PCM output |

Invalid headers, non-positive or non-finite 80-bit sample rates, out-of-range step indices, misaligned packet payloads, truncated files, or trailing bytes raise `Ima4Error`.

## Layout

- `ima4kit/ima4.py` — `IMA4QT00` container parser and `ADPCM_IMA_QT` decoder
- `ima4info.py` — CLI entry point printing JSON
- `examples/` — sample `.ima4` files
- `tests/` — unit tests

## Running

```
python3 ima4info.py examples/qt_mono.ima4 examples/qt_stereo.ima4
python3 -m unittest discover -s tests
```
