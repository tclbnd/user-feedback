# dfpwmkit

Decoder check for DFPWM1a (`.dfpwm`) 1-bit adaptive audio packs. `dfpwminfo.py`
decodes each packet into unsigned 8-bit PCM (`u8`) samples with persistent
filter state across packets and prints one JSON summary per file.

## File layout

| bytes | content |
|---|---|
| 8 | `DFPWM001` |
| 2 | sample rate (`u16` little-endian, non-zero, e.g. `48000`) |
| 1 | channels (`u8`, non-zero) |
| 1 | reserved (`0`) |
| 4 | packet count (`u32` little-endian) |
| | for each packet its length (`u32` little-endian) and raw DFPWM1a bytes |

## Output

| field | meaning |
|---|---|
| `rate`, `channels`, `samples_per_channel`, `bytes` | metadata and decoded byte count |
| `head`, `tail` | first 8 and last 4 unsigned 8-bit PCM samples |
| `crc32` | lower-case hex CRC-32 of all decoded `u8` PCM bytes |

## Decoding

`dfpwmkit/dfpwm.py` implements the DFPWM1a decoder:

- bits are read **least significant bit first**;
- each channel has its own adaptive state machine with a signed **charge**
  accumulator, an adaptive **response strength**, an anti-stall crossing
  step and a **first-order low-pass** filter over `charge * strength`;
- state and filter contents are **carried across packet boundaries**, so
  packets can be cut anywhere a whole frame allows;
- multi-channel packs are decoded by **interleaving frames** (`channels`
  samples per frame), and a packet whose sample count is not a whole
  number of frames is rejected.

## Layout

- `dfpwmkit/dfpwm.py` – DFPWM1a state machine and decoder
- `dfpwminfo.py` – command line
- `tests/test_dfpwm.py` – unit tests

## Running

    python3 dfpwminfo.py examples/tone_mono.dfpwm examples/stream_multi.dfpwm
    python3 -m unittest discover -s tests
