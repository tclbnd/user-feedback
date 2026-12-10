# crdtsync

A C++17 deterministic simulator for offline edits across 1–16 replicas.
The engine uses the standard library and runs without external services.

## Build and run

- `make` builds the release executable.
- `./crdtsync run <ops.txt>` reads commands in file order and emits JSON Lines.
- `make test` runs the supplied smoke tests. `make asan` runs separate address and undefined-behavior checks.
- `make bench` reports one JSON line from the release build. `make clean` removes generated outputs.

## Script input

The first nonblank line is `REPLICAS N`. Lines beginning with `#` after optional whitespace are comments.
Use whitespace between arguments and printable ASCII tokens for elements, keys and values.
Replica IDs are numeric and start at 1. Edits at a replica use successive IDs `replica:sequence` starting at 1.

| Command | Effect |
| --- | --- |
| `ADD R element` | Add a fresh tag, even when the element is already visible. |
| `REMOVE R element` | Remove all tags for the element observed and still live at R. |
| `PUT R key value` | Write one register entry. |
| `INSERT R anchor hh` | Add one byte given by two hexadecimal digits after a locally known insertion or `ROOT`. |
| `DELETE R id` | Delete a locally known insertion. Repeating a delete is allowed. |
| `LINK A B UP` / `LINK A B DOWN` | Set the symmetric link between distinct replicas. Links start up. |
| `BROADCAST R id` | Offer a locally known edit to all other replicas, including peers currently disconnected. |
| `DELIVER R id` | Deliver an offered edit from any connected broadcaster. The offer remains available for replay. |
| `SYNC_ANTI_ENTROPY A B` | Exchange missing edits in both directions over an up link, including edits already relayed to either peer. |
| `FRONTIER R` / `STATE R` | Inspect confirmed causal receipt or visible state. |
| `GC_TOMBSTONES` | Reclaim stable deletion markers across all configured replicas. |

## Merge and stability

- Observed-remove set membership is the union of surviving tags. A concurrent fresh tag survives a removal.
- Map writes order by the numeric pair (Lamport timestamp, replica ID), with the larger pair winning. Each local edit increments the clock after observing received timestamps.
- Text traverses the RGA tree in depth-first preorder. Siblings order by the same pair, greatest first. A missing ancestor hides its subtree until that ancestor is attached.
- A deleted insertion remains addressable as an anchor. A late child retains its relative position even after collection.
- Broadcast carries the edit's causal context. Receipt may be out of order, but the reported frontier covers only gap-free sequences whose transitive dependencies have been received.
- Stability is the componentwise minimum of all reported frontiers, including disconnected replicas.
- Compaction clears deletion markers while keeping receipt history and text anchors. Replays remain idempotent after collection.

## Output

Edits emit `op: "edit"` and `id`. Link and broadcast commands are silent.
`deliver` emits booleans `accepted` and `new`. `frontier` emits `replica` and `clock` in replica order.
`state` emits `replica`, sorted `set`, `map`, lowercase `text_hex`, visible-state `digest` and local marker count `tombstones`.
The digest is 16 lowercase hex digits. It depends only on visible set, map and text bytes.
`gc` emits `stable` and the number of markers physically removed across replicas in `reclaimed`.
`sync` emits `blocked`, `sent_ops`, `payload_bytes`, `sent_bytes`, `digest_checks`, `branch_checks` and `leaf_checks`.
A down link or self-sync sends zero bytes. Identical histories exchange only the pair of root digests.
Merkle trie comparisons exchange 16 bytes per digest pair, 4 per differing internal node's child masks and 16 per differing leaf's 64-bit occupancy masks.
Operation payloads use 13 header bytes (kind, ID, time) and 4 per replica. Add uses a 4-byte length plus its token, put uses two such strings, and remove adds a 4-byte count and 4 bytes per tag.
Text insert uses 5 extra bytes (anchor and byte). Text delete uses 4 extra bytes (ID). `sent_bytes` is the sum of operation payloads and summary traffic.
Invalid commands, numbers, edit references or files exit 2 with a diagnostic. A blocked delivery or unoffered ID returns `accepted: false`.

## Benchmark

Eight replicas perform 60,000 mixed edits across two isolated groups with shuffled delivery and duplicate replay before healing.
Fifty subsequent low-difference rounds exchange two edits apiece. Traffic counters cover these fifty rounds.
The report includes convergence, per-replica hashes, workload and traffic counts, `ideal_bytes`, `byte_amp` (wire bytes divided by ideal payload bytes) wall `seconds` and per-round maxima `max_round_sent_ops` and `max_round_byte_amp`.
The bounds are 100 transmitted operations, two per round, byte amplification at most 18 per round, at most 0.65 seconds and peak RSS at most 64 MiB.
