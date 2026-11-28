# cinkit

Check for the id Software cinematic files (`.cin`, the Quake II cut-scene
format) the team re-encodes. `cininfo.py` reads each file, decodes every
video frame with the file's Huffman tables and current palette, collects the
interleaved audio, and prints one JSON summary per file.

## File layout

The file exactly as shipped: the five little-endian `u32` header values
(width, height, audio sample rate, bytes per audio sample, audio channels;
a sample rate of 0 means no audio), the 64 KB of Huffman tables, then the
chunks to the end of the file or an end-of-file command.

Each chunk starts with a little-endian `u32` command. `1` means a new
768-byte palette follows, `2` is the end-of-file command (parsing stops
there and any trailing bytes are ignored), anything else is a plain frame.
After the optional palette comes a `u32` frame size and the frame body: a
`u32` pixel count followed by the Huffman bitstream. Frames carrying audio
are followed by that frame's audio bytes.

The picture starts black and every frame is a whole picture. Pixels are
order-1 Huffman coded: 256 contexts, one per possible previous pixel value,
with decoding starting in context 0. The context is the previous pixel and
is *not* reset at row boundaries. Bits are read low bit first, and the
trees are rebuilt with the smallest-count merge, ties taking the lowest
node index. A frame that cannot be decoded is reported with `crc32` and
`colours` `null`.

### Palette

A normal hardware palette stores six bits per channel (every byte ≤ 63);
each channel is widened to eight bits by replicating its top two bits
(`(c << 2) | (c >> 4)`, so 63 becomes 255). Files that instead store a full
8-bit palette (any byte above 63) are used verbatim rather than shifted and
wrapped, which would bleach the colours.

### Audio

The audio per video frame alternates, starting with the short chunk:
`floor(rate / 14)` and `ceil(rate / 14)` sample groups respectively. Eight-bit
audio is unsigned PCM centred on 128 and widened to 16 bits by shifting left
eight (a scale of 256); 16-bit audio is read signed directly.

## Output

| field | meaning |
|---|---|
| `width`, `height` | picture size |
| `frames` | one object per video frame: `palette` (whether a new palette arrived with it), `crc32` of the frame as RGB24 (8 bits per channel, rows top to bottom, lower-case hex) and `colours` (distinct palette indices in the frame) |
| `ended_by` | `"end"` for an end-of-file command, `"eof"` when the data simply ran out |
| `audio` | `null` without audio, otherwise `rate`, `channels`, `bits`, `samples` (per channel), `peak` and `crc32` of the audio as signed 16-bit little-endian samples (8-bit audio widened by 256) |

## Layout

- `cinkit/idcin.py` – chunk reader, Huffman trees and frame decoder
- `cininfo.py` – command line

## Running

    python3 cininfo.py examples/intro.cin examples/silent.cin
    python3 -m unittest discover -s tests
