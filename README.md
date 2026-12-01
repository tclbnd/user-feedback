# xfacekit

Decoder check for 48x48 monochrome X-Face (`.xface`) avatar images used in mail
and Usenet headers. `xfaceinfo.py` decodes each file into a 48x48 MSB-first
1-bit bitmap (`288` bytes, `1 = black`, `0 = white`) and prints one JSON summary
per file.

## Input

Raw base-94 printable ASCII X-Face payload (`0x21..0x7E`), optionally folded
across multiple lines with whitespace or terminated by a NUL byte.

## Output

| field | meaning |
|---|---|
| `width`, `height` | always `48`, `48` |
| `digits` | count of printable X-Face characters consumed |
| `black`, `white` | counts of `1` and `0` pixels |
| `picture_crc32` | lower-case hex CRC-32 of the 288-byte packed MSB-first bitmap |

An empty input or one without any printable X-Face characters gets an `error`
entry instead.

## Layout

- `xfacekit/tables.py` – probability ranges and 12-neighbour prediction tables
- `xfacekit/xface.py` – X-Face decoder
- `xfaceinfo.py` – command line

## Running

    python3 xfaceinfo.py examples/smile.xface examples/checker.xface
    python3 -m unittest discover -s tests
