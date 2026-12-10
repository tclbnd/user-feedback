# paxoslog

paxoslog replays a deterministic Multi-Paxos cluster with a 32-register state machine.
It requires a C++17 compiler, Make and Python 3 on Linux or macOS.

## Build and run
```sh
make
./paxoslog run examples/sequence.txt
./paxoslog bench
make test
make asan
```

## Scenario format
The first nonempty line is `CLUSTER nodes window interval`. Use 3, 5 or 7 nodes, numbered from 0.
Window is 1–256 slots beyond the leader's applied range. Interval is 0–65,536 applied slots, with 0 disabling automatic compaction.
Fields are separated by spaces or tabs. Text after `#` is ignored. Only `STEP` advances the network clock.

| Line | Effect |
| --- | --- |
| `ELECT node` | Start a new election at this node. Candidates retransmit the current round and use staggered backoff after preemption. |
| `SET node slot key value` / `ADD node slot key value` | Queue a command at a free slot in the current leader's window. |
| `READ node key tag` | Read a register through the current leader. The tag is 1–32 ASCII letters, digits, underscores or hyphens. |
| `STEP ticks` | Process all due messages and maintenance through the new tick. Ticks are 0–1,000,000 per step. |
| `LINK from to UP/DOWN` | Open or close a directed link. |
| `CUT a b` / `HEAL a b` | Close or open both directions between distinct nodes. |
| `WIRE from to kind delay drop copies` | Set a directed message rule. Delay is 1–1,000,000 ticks, drop is the next 0–1,000,000 eligible sends, and copies is 0–4 extra copies one tick apart. |
| `CRASH node` / `RESTART node` | Stop or restart a node, retaining persistent consensus and application state. |
| `SNAP node` / `SYNC node` | Compact the local applied range, or request catch-up from this leader without waiting for its next heartbeat. |
| `STATE node` / `SLOT node slot` / `METRICS` | Inspect state, a slot, or network and consensus counters. |

Slots are 1–1,000,000. Keys are 0–31 and start at zero. Values are signed 64-bit decimals and ADD wraps modulo 2⁶⁴.
Remote messages take one tick by default. Local messages take zero ticks. Equal delivery ticks use send order.
Wire kinds are PREPARE, PROMISE, ACCEPT, ACCEPTED, COMMIT, PING, PONG, REJECT, and INSTALL_SNAPSHOT.
A closed link drops sends and deliveries. A stopped receiver drops arrivals. A crashed sender's in-flight messages can still arrive.
Persistent state includes promised and issued ballots, accepted and learned slots, the applied range, snapshots, and outstanding lease grants.

## Output
Each result is one JSON object per line. Input errors exit 2 with a line diagnostic.
`submit` reports queued, occupied, window or unavailable. Queuing is asynchronous and does not indicate a completed write.
`read` echoes the tag and reports ok with value and applied, or unavailable by the first maintenance tick at or after its 20-tick deadline.
Reads need a current majority lease and a complete recovered range. Grants expire 24 ticks after the request was sent.
`slot` reports empty, accepted, chosen or trimmed. Accepted and chosen slots include ballot, command, key and value.
`state` includes role, up, ballot, promised, applied, base, retained, writes, hash, and all 32 values.
`applied` is the last consecutively applied slot and `base` is the compaction frontier. `writes` excludes NOOPs.
`hash` starts at 14695981039346656037. For each applied slot, XOR and multiply by 1099511628211 for each word of (slot, opcode, key, value), modulo 2⁶⁴. Opcodes are NOOP=0, SET=1 and ADD=2.
`metrics` counts sends dropped, extra copies, election and decision events, out-of-order learning (`reordered`), trimming, installs, and faults.
`bench` reports wall `seconds`, `peak_rss_bytes`, and per-replica digests and values for independent 5- and 7-node runs.
Each run covers 50,000 commands and 40 leader switches with symmetric partitions, packet loss and replay, crash/restart and periodic snapshots. The combined budget is 0.65 seconds and 64 MiB peak RSS.

## Consistency
Only a current majority can choose a slot. A succeeding leader recovers the value at the highest reported accepted ballot for each open slot.
It fills slots through the highest recovered slot with NOOP only where the election majority has no value.
Decisions may arrive out of order. The state machine only applies consecutive chosen slots.
Snapshot transfer advances the compaction frontier monotonically and preserves accepted and chosen records beyond it.
After network delivery becomes reliable in a connected majority, retries and heartbeats drive election and catch-up.
