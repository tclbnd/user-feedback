# mpstream

mpstream reads multiplexed inference responses with nested multipart content. It uses C11 and the system's POSIX interfaces. It has no third-party dependencies.

    make
    ./mpstream parse examples/session.bin
    ./mpstream parse - --chunk-size 1 < examples/session.bin
    ./mpstream parse examples/session.bin --rand-chunk 42 31
    ./mpstream bench
    make test
    make asan

`parse FILE` accepts a filename or `-` for stdin. `--chunk-size N` caps each OS read. `--rand-chunk SEED MAX` requests sizes from 1 through MAX using an unsigned decimal 64-bit seed. The actual request is capped at 65536 bytes and at N when both options are present. N and MAX accept decimal values from 1 to 16777216. Protocol results go to stdout. Exit status 0 means accepted input, 1 means a protocol error, and 2 means a CLI, I/O, or allocation failure. Status 2 has a diagnostic on stderr.

## Wire format

A record starts with ASCII MP, a flags byte, a zero reserved byte, an unsigned 16-bit stream ID and an unsigned 32-bit body length. Both integers are big-endian. Only flag bit 0 (FIN) is assigned. All IDs and zero-length record bodies are legal. Packets carry consecutive bytes of a single message on their ID. Streams can overlap in time. A successful message needs FIN, including when an empty FIN packet follows its last content packet. The same ID may start a new message once its previous FIN has been consumed.

Each message starts with `Boundary: TOKEN\r\n\r\n`, followed by its first delimiter line. Delimiter lines are exactly `--TOKEN\r\n` and `--TOKEN--\r\n`. A closing line is required for every container. Except for the first delimiter after a container declaration or headers, the CRLF preceding a leaf's delimiter belongs to the delimiter. A leaf with no content still uses that separator CRLF. Additional adjacent CRLFs stay in the content. Delimiter-like text without a leading CRLF or with an extra character after the exact delimiter stays in the body. The protocol has no preamble or epilogue.

Boundaries are case-sensitive and 1 to 70 bytes long. They can contain ASCII letters, digits, apostrophe, parentheses, plus, underscore, comma, hyphen, dot, slash, colon, equals, question mark, and interior spaces. Part headers use CRLF, end with an empty line, and have a maximum of 1024 bytes per line before CRLF. Header names, media types, parameter names and encoding are case-insensitive. Additional headers are accepted as ASCII header lines. A part may have one Content-Type and one Content-Transfer-Encoding. The latter accepts only base64. Content-Type parameters use token or quoted values. Multipart types are mixed and related, require a boundary parameter, and have no transfer encoding. Use a quoted value for a boundary containing delimiters or spaces. A boundary cannot repeat an active boundary. The root is followed by at most sixteen nested multipart levels. After a child's closing line, the next parent delimiter starts immediately or after one additional CRLF. A parent cannot end while a child is still open. If a line matches two active delimiters, it belongs to the innermost matching container.

A leaf without transfer encoding is text/plain by default and must contain valid UTF-8. All physical line breaks in the message are CRLF. An attachment's Base64 can fold at CRLF, including within a quartet. Padding is restricted to the last quartet and unused tail bits must be zero. Unpadded complete quartets and empty attachments are valid. The decoded byte count and hash describe the entire attachment.

In a text leaf, a complete <tool_call> starts a tool call and </tool_call> outside a JSON string closes it. A partial opening tag at the end of a leaf stays in the text. A call contains exactly one JSON object, with optional whitespace before or after it. Objects and arrays count toward a JSON depth limit of 64. Strings must escape control bytes and pair UTF-16 surrogate escapes. The tool digest uses the original JSON bytes with whitespace outside strings removed. Member order, repeated keys, escape spelling and number spelling are preserved. Attachments hash decoded bytes. Both digests are FNV-1a 64-bit with offset basis cbf29ce484222325 and multiplier 100000001b3, printed as 16 lowercase hexadecimal digits.

## Output

Each stdout line is a JSON object with `stream` (numeric ID) and `type`.

| Type | Other fields |
| --- | --- |
| text | content |
| tool_call | params_hash |
| attachment | bytes, hash |
| fin | None |
| error | code |

Text occurs in runs of at most 4096 UTF-8 bytes. Each run contains as many full scalars as fit up to a tool call or the end of the leaf. Empty runs have no event. A tool event follows any text preceding it. Attachment events are emitted at leaf completion. The same wire bytes always produce the same event sequence and exit status, even when read at different boundaries. Within each ID, the logical output is independent of outer packet sizes. Across IDs, events follow the order in which enough bytes arrive to emit them.

A rejected stream emits one error and skips packets on that ID through the next FIN, which permits reuse. Earlier events stay in the output. For a bad flags or reserved byte, the payload is skipped using the declared size. An unknown magic ends outer parsing. At physical EOF, unfinished IDs report in ascending order after any outer error.

| Code | Condition |
| --- | --- |
| ERR_MAGIC | Wrong magic, reported on stream 0 |
| ERR_RESERVED, ERR_FLAGS | Nonzero reserved field or unknown flag bits, with reserved checked first |
| ERR_TRUNCATED_FRAME | Incomplete outer header or payload, reported on stream 0 if the ID is unavailable |
| ERR_BOUNDARY, ERR_DEPTH | Invalid declaration, delimiter or active boundary collision, or too many nested multiparts |
| ERR_HEADER, ERR_LINE_LIMIT | Invalid or unsupported header or overlong structural line |
| ERR_CRLF, ERR_UTF8 | Bare line ending or invalid UTF-8 |
| ERR_BASE64 | Invalid attachment alphabet, length, padding or unused bits |
| ERR_JSON, ERR_JSON_DEPTH | Invalid tool object or too many nested JSON containers |
| ERR_TOOL_UNCLOSED | Part ended with a tool call still open |
| ERR_MULTIPART_END, ERR_TRAILING_DATA | An unfinished message or bytes after the root closing line |
| ERR_MISSING_FIN | Complete multipart message without a transport FIN |

## Replay

`bench` replays exactly 33554432 wire bytes using the normal parser and serializer, with events written to the null device. Reports contain bytes, events, seconds (monotonic wall time) and mb_s (MiB/s). The minimum replay throughput is 180 MiB/s and the maximum process peak RSS is 16 MiB. The operating system measures peak RSS.

Streaming leaves have no fixed body capacity: text is emitted in bounded runs, tool parameters are validated as they arrive, and attachments are decoded incrementally, so arbitrarily large parts stay within the memory bound.
