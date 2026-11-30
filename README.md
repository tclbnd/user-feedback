# lmlm4kit

Linux Media Labs MPEG-4 (`.lmlm4`) sector-aligned multimedia container demuxer.

## Output

`lmlm4kit.lmlm4.parse(data: bytes) -> dict` returns:

| Field | Description |
|---|---|
| `streams` | Number of active media stream types observed (`1` or `2`) |
| `channels` | Sorted list of unique channel numbers seen in packet headers |
| `frames` | Total number of demuxed video frames (`I` + `P` + `B`) |
| `keyframes` / `p_frames` / `b_frames` | Counts of `I`, `P`, and `B` video frames |
| `audio_frames` | Total number of demuxed MPEG-1 Layer II audio packets |
| `padding_bytes` | Total alignment padding bytes skipped across all packets |
| `video_bytes` / `audio_bytes` | Total raw video / audio payload bytes extracted |
| `video_crc32` / `audio_crc32` | Hex CRC-32 of concatenated video / audio packet payloads |

Empty inputs, invalid `frame_type` (`3` or `> 4`), invalid `packet_size` (`<= 8` or `> 1048576`), missing sync/start code on the first packet, or truncated payloads/padding raise `Lmlm4Error`.

## Layout

- `lmlm4kit/lmlm4.py` — demuxer implementation
- `lmlm4info.py` — CLI entry point printing JSON
- `examples/` — sample `.lmlm4` files
- `tests/` — unit tests

## Running

```
python3 lmlm4info.py examples/mixed_av.lmlm4 examples/exact_sector.lmlm4
python3 -m unittest discover -s tests
```
