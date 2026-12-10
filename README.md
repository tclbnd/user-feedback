# tricolorgc

A deterministic C++17 managed heap simulator. A trace interleaves application
commands and collector slices on one thread, so the same trace is reproducible.
The heap uses 64-slot pages. IDs name live objects and addresses name physical
slots. Addresses start at 1. Each object carries an unsigned 64-bit payload.

## Build and run

```sh
make
./tricolorgc run examples/collection.trace
./tricolorgc bench
make test
make asan
```

## Trace input

One command per line, with whitespace between tokens. Blank lines and text
after # are ignored. Integers are unsigned decimal. IDs are positive 32-bit
values and may be reused after collection. Free slots are used before heap growth.

| Command | Meaning |
| --- | --- |
| `NEW_OBJ id Y\|O payload` | Allocate a young or old object with empty fields. |
| `SET_FIELD id s0\|s1\|w0\|w1 target` | Replace one strong or weak field. Target is a live ID or `null`. |
| `ROOT_ADD id` / `ROOT_DEL id` | Add a live ID to the root set or remove an ID. Repeats are harmless. |
| `GC_BEGIN FULL\|MINOR` | Start a cycle. Starting again while busy is an error. |
| `GC_STEP budget` | Scan at most budget queued objects. Zero and idle steps do nothing. |
| `GC_FULL` / `GC_MINOR` | Finish any in-flight cycle and run a fresh full or young-only cycle to completion. |
| `COMPACT` | Finish an in-flight cycle, then pack survivors. With no active cycle, every allocated object survives the move. |
| `SNAPSHOT tag` | Emit one JSON object. Tags are 1–64 ASCII letters, digits, dots, dashes or underscores. |

Seeding and the final sweep are atomic. A positive slice that drains the queue
also sweeps. The full cycle preserves objects strongly reachable at its start
and those made reachable during the cycle. Allocations during the cycle survive
that cycle. A fresh full cycle on a quiescent graph reclaims all unreachable
objects, including cycles. Minor cycles treat all old objects as outside their
collection scope, and include their outgoing strong edges to young objects.
A young object promotes at age 2 after two surviving minor cycles. New objects
start at age 0. Old objects keep their age. Full cycles leave age unchanged.
Weak fields do not keep targets alive. Every surviving field whose target is
reclaimed in a sweep becomes null before any released slot can be reused.

## Output

A snapshot reports `tag`, `mode` (idle/full/minor), `scanned` (this or last cycle),
`span` (highest slot reserved), `holes` (unused slots in the span), `roots`
(sorted addresses) and `objects` (sorted by ID). Objects have `id`, `addr`,
`gen`, `age`, `payload`, `strong` and `weak`. Each field pair is in slot order
and contains physical addresses or JSON null. Packing preserves address order
and all logical edges. The packed addresses are 1 through the live count.
Malformed traces exit nonzero with the source line number on stderr.

`bench` emits one JSON record with 300000 allocations, 1000000 writes, cycle
and compaction counts, a survivor checksum, and the error counts `live_lost`,
`dead_leaked`, `dangling_weak` and `graph_errors`. Each error count and the
maximum post-compaction `fragmentation` (holes/span, zero for empty) must be 0.
The full workload including checks must take at most 0.65 `seconds` and use
at most 64 MiB in `peak_rss_mib`. The sanitizer run must produce no diagnostics.
