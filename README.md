# respstream

A C11 command-line reader for multiplexed RESP3 streams and text carrying tool calls. The program uses the host C and POSIX libraries. Build with make and run the example with the following commands.

    make
    ./respstream parse examples/session.bin
    ./respstream parse input.bin --chunk-size 1
    ./respstream parse input.bin --rand-chunk 42 31
    ./respstream bench --bytes 33554432
    make test
    make asan

Use a filename or a single hyphen for stdin. A chunk size sets the maximum number of bytes requested in each read. Random reads request between 1 and MAX bytes with reproducible choices for an unsigned 64-bit SEED, including zero. When both options are supplied, the explicit size also caps the request. Sizes range from 1 through 16,777,216. Exit status 0 means the input was accepted, 1 means at least one protocol error occurred, and 2 means invalid CLI arguments or an I/O failure. Protocol events go to stdout and CLI or I/O diagnostics go to stderr.

## Wire format

Each packet begins with ASCII RS, followed by a flags byte, a zero reserved byte, a two-byte stream ID, a four-byte payload length, and exactly that many payload bytes. Integers in the packet header are big-endian. Flags 1 and 2 mean FIN and PUSH, respectively, and may appear together. All 65,536 IDs are available. Empty packets are valid. Packets preserve byte order on their own ID and can carry partial or multiple values. FIN closes that ID and allows it to be reused.

Values on each ID are RESP3 simple strings (+), simple errors (-), signed 64-bit integers (:), bulk strings ($), verbatim strings (=), arrays (*), maps (%), sets (~), attributes (|), and pushes (>). Lengths and counts use unsigned decimal without leading zeroes, except $-1 and *-1, which represent null. The sign on an integer is optional. Lengths are byte counts. A verbatim body begins with three visible ASCII format bytes and a colon. Its declared length includes those four bytes. Keys and values each count as one child of a map or attribute. After its pairs, an attribute decorates the next value at the same nesting level. A second attribute cannot take that value's place. An attribute and its decorated value together fill one slot in an enclosing container. The maximum container nesting is 64, including attributes, pushes and empty containers.

A streamed bulk begins with $? followed by CRLF. Each positive chunk consists of a semicolon, its decimal byte count, CRLF, its content, and another CRLF. A zero chunk written as ;0 followed by CRLF ends the value. Its logical text is the concatenation of the chunk contents. All line and body terminators are CRLF. Text is valid UTF-8 with no raw bytes below 0x20. JSON whitespace outside strings can use space, tab, CR and LF inside length-delimited carriers. A simple string or error still ends at its first line terminator.

## Tool calls

Tool markers apply in streamed bulks, txt verbatim values, and strings in a push context. PUSH applies to values starting in the flagged packet and their descendants. The RESP3 push value also gives its descendants push context. A tool begins with <tool_call> and ends with </tool_call> outside of a JSON string. An opening marker's incomplete match is ordinary text. Markers belong to individual string values. The body must be exactly one JSON object with optional surrounding JSON whitespace. JSON strings must escape control characters and use paired UTF-16 surrogate escapes. A closing marker inside a quoted parameter is parameter text.

The canonical bytes for hashing are the JSON source with whitespace outside strings removed. Member order, repeated member names, number spelling and string escapes are preserved. The FNV-1a 64-bit digest starts at cbf29ce484222325 and, for each canonical byte, applies XOR followed by multiplication by 100000001b3 modulo 2^64. Output uses 16 lowercase hexadecimal digits. The params field contains the JSON object.

## Output

Each line is an independent JSON object with stream (the numeric ID) and type. Events follow wire encounter order, and events within a stream keep logical value order. The following fields depend on the type.

| Type | Other fields |
| --- | --- |
| simple, simple_error, streamed_bulk, null | None |
| integer | value (signed integer) |
| bulk | length (body bytes) |
| verbatim | format and length (text bytes after the four format bytes) |
| array, map, set, attribute, push | count (declared elements or pairs) |
| text | content (nonempty text) |
| tool_call | params and params_hash |
| fin | None |
| error | code |

A string marker precedes its content. Text is emitted in runs of up to 4096 UTF-8 bytes, split at scalar boundaries, tool calls and the end of the value. A run fills as many whole scalars as fit. An empty string produces its marker alone. These boundaries are independent of reads and transport packets. Containers emit their marker followed by children's events in order. An attribute's target follows its metadata. A successfully processed FIN emits a fin event, including for an empty stream. Physical EOF allows complete values on IDs without FIN and emits no extra fin. At physical EOF any newly discovered incomplete IDs are reported in ascending order after outer packet errors.

An error stops further events on its ID up to and including the next FIN. That FIN permits reuse of the ID. Events already emitted for a valid part stay in the output. Reserved and flag errors skip the payload of that packet using its declared length. Unknown magic stops packet processing at that point.

| Code | Condition |
| --- | --- |
| ERR_MAGIC | Packet magic mismatch, reported on stream 0 |
| ERR_RESERVED, ERR_FLAGS | Nonzero reserved byte or unknown flags, with reserved checked first |
| ERR_TRUNCATED_FRAME | Incomplete outer header or payload, reported on stream 0 if the ID is unavailable |
| ERR_TYPE, ERR_INTEGER, ERR_LENGTH, ERR_VERBATIM | Unknown value tag, invalid integer, invalid length or count, or invalid verbatim format or length below four bytes |
| ERR_CRLF | Invalid RESP line or body terminator |
| ERR_CHUNK_LENGTH, ERR_CHUNK_END | Invalid chunk header, or an unfinished streamed bulk at FIN or EOF |
| ERR_UTF8, ERR_CONTROL | Invalid UTF-8 or an unescaped control byte in carrier text |
| ERR_JSON, ERR_TOOL_UNCLOSED | Invalid JSON object, or end of a value or stream with an open tool marker |
| ERR_DEPTH | More than 64 container levels |
| ERR_ATTRIBUTE_CHAIN, ERR_ATTRIBUTE_TARGET | A second attribute in place of a target, or a missing target |
| ERR_TRUNCATED_RESP | Another unfinished RESP value at FIN or EOF |
| ERR_RESOURCE | Allocation failure during parsing |

## Benchmark

The default 32 MiB replay mixes interleaved IDs, RESP containers, Unicode verbatim text, streamed chunks, tool markers, and FIN. The same parser and event serialization run with the events discarded. Output is a single JSON line with bytes (wire bytes), events (number of events), seconds (monotonic elapsed time for generation and replay) and mb_s (MiB per second). Custom byte counts start at 13. The standard replay target is at least 90 MiB/s and at most 16 MiB peak RSS. Use the operating system's process measurements for RSS.

Protocol background is available in the [Redis RESP specification](https://redis.io/docs/latest/develop/reference/protocol-spec/) and [RFC 8259](https://www.rfc-editor.org/rfc/rfc8259.html). This command uses the wire and output contract above.
