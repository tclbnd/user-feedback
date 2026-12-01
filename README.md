# fourxmkit

4X Technologies (`.4xm`) RIFF multimedia container demuxer.

## Output

`fourxmkit.fourxm.parse(data: bytes) -> dict` returns:

| Field | Description |
|---|---|
| `width` / `height` | Video dimensions (`0` if no video track declared) |
| `video_version` | 32-bit video extradata/version value from `vtrk` (`0` if absent) |
| `fps` | Frame rate from `std_` rounded to 4 decimals (`1.0` if omitted) |
| `frames` | Number of demuxed video chunks (`ifrm`/`pfrm`/`cfrm`/`ifr2`/`pfr2`/`cfr2`) |
| `video_pts_list` | List of integer video PTS values corresponding to each demuxed video chunk |
| `video_tag_counts` | Mapping of observed video chunk FourCC strings to counts |
| `video_crc32` | Hex CRC-32 of concatenated video chunk payloads (excluding the 8-byte chunk headers) |
| `audio_tracks` | List sorted by `track_id` of dicts: `track_id`, `codec` (`"adpcm_4xm"`, `"pcm_u8"`, or `"pcm_s16le"`), `channels`, `sample_rate`, `bits`, `packets`, `total_samples`, `audio_pts_list`, `crc32` |

Malformed RIFF/4XMV framing, duplicate track IDs, invalid track parameters, video chunks without `vtrk`, or truncated payloads raise `FourxmError`.

## Layout

- `fourxmkit/fourxm.py` — demuxer implementation
- `fourxminfo.py` — CLI entry point printing JSON
- `examples/` — sample `.4xm` files
- `tests/` — unit tests

## Running

```
python3 fourxminfo.py examples/mixed_streams.4xm examples/sparse_tracks.4xm
python3 -m unittest discover -s tests
```
