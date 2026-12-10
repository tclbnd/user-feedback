# kademlia

A deterministic, discrete-event simulation of a 64-bit Kademlia network.
Build with `make` using a C++17 compiler and the standard library.
Run `./kademlia run case.txt` or `./kademlia bench`.
Run `make test` for the public smoke test and `make asan` for ASan and UBSan.

## Case input

Use whitespace-delimited commands, one per line. A hash starts a comment.
Integers are unsigned decimal or hexadecimal starting with `0x`.
The first command is `CONFIG k alpha seed delay loss lease`.
Bounds are k 1–32, alpha 1–16, delay 1–64, loss 0–100, lease 1000–100000000 ticks.

- `NODE id` registers a distinct, initially live node in group zero, up to 1024 nodes.
- `LINK a b` adds a bidirectional introduction and transport edge. Up to 32 per node.
- `DOWN id`, `UP id`, and `GROUP id group` change availability or the group (0–65535).
- `AT tick DOWN id`, `AT tick UP id`, or `AT tick GROUP id group` queues an absolute change.
- `WAIT ticks` advances by at least that duration and runs maintenance. `CLOCK` reads time.
- `SEEN owner peer` simulates an authenticated incoming contact.
- `ROUTE owner level` lists one routing bucket (0–63) from oldest to most recent.
- `FIND_NODE origin key` locates peers. `STORE origin key value` writes to the nearest peers.
- `FIND_VALUE origin key` fetches the newest version. `COPIES key` lists live, unexpired holders.
- Values are 1–128 characters from letters, digits, underscore, hyphen, period, colon and slash.

## Topology and delivery

Only live nodes connected by live same-group edges can exchange messages.
A routed exchange may address a known node anywhere in that component.
Across changes the final result belongs to the topology in which the query completes.
Scheduled changes are ordered by insertion at equal times and precede delivery at that tick.
Each remote attempt has request and reply delays of 1 through delay ticks.
The seed and send order determine whether the first request or reply is dropped.
A timeout is 2 × delay + 1 ticks. The one retry delivers if connectivity stays intact.
Alpha caps concurrent remote requests in a lookup or write. A local request consumes no RPC.

## Routing and storage

Bucket level is the highest set bit of the XOR distance to a distinct peer.
A full bucket protects its oldest entry with a ping. Success moves it to the tail.
After an unanswered ping a reachable candidate may replace an unreachable oldest entry.
The exact list includes the origin when eligible and orders live reachable nodes by unsigned XOR distance.
A cold iterative walk follows introductions and up to k routing hints per reply. A topology change invalidates that evidence.
With N registered nodes, a cold lookup in a stable topology sends at most 2 × (N − 1 + k) remote attempts.
Warm requests contact the nearest min(k, reachable count) peers, with up to two attempts per remote peer.
A successful write gets a monotonically increasing version and places one copy at each destination.
An interrupted write is retried in the new topology using the same version. An offline origin returns an empty result.
Copies expire at the lease deadline even on offline nodes. Restart preserves data within its lease.
Topology repair and periodic maintenance renew the newest available version from surviving copies.
Old placements may coexist until expiry. A healed component reconciles versions before serving the next request.

## Output

Observations print one JSON object per line with an uppercase `op`.
Lookup/write fields are `ids`, `found`, `value`, `version`, `rpcs`, `retries`, `peak`, `tick`.
`found` is true for a successful write or a value hit. Absent values use empty text and version zero.
`rpcs` counts remote sends including retries and cold discovery. Maintenance has its own counter.
`ROUTE` and `COPIES` return `ids`. `CLOCK` returns `tick`. `SEEN` returns its ping `rpcs`.
Invalid input prints a diagnostic to stderr and exits 2.

Bench runs 512 nodes over 40 phases with 205 offline per phase and repeated split/heal cycles.
It checks 10,000 writes, 10,000 cross-origin reads, exact nearest sets and additional recovery reads.
The JSON summary includes `seconds`, `hits`, `nearest_hits`, `max_rpcs`, `peak`, and recovery and traffic counters.
The release target is at most 0.65 seconds, 64 MiB peak RSS and 10 remote sends per warm operation.
