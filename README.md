# chandysnap

A deterministic logical-time simulator for a strongly connected ledger cluster.
Build with `make` using a C++17 compiler. Run `make test` and `make asan`
for the public tests and the AddressSanitizer/UndefinedBehaviorSanitizer run.

## Input
```
./chandysnap run examples/overlap.txt
./chandysnap bench
```
An event file begins with `NODES n` (1–256) and zero or more `LINK from to delay` lines.
Node IDs are integers in `[0,n)`. Links are unique, directed and have distinct endpoints.
Both directions of connectivity are required over paths. A single node needs no links.
Blank lines, whitespace and comments following `#` are ignored.
Events have nondecreasing integer times and are executed in file order at equal times.
```text
t XFER from to amount [delay]
t LOCK node home resource
t UNLOCK node home resource
t INIT_SNAP id node
```
Times are 0–10^12 and delays 1–10^12 ticks. A transfer may override its link delay.
Every remote operation uses an existing direct link. Local lock operations are immediate.
Deliveries run before inputs at the same tick. A channel preserves enqueue order,
including audit traffic, even when nominal delivery times would overtake earlier sends.
Across channels, equal delivery times break ties by global enqueue order. EOF drains mail.
An audit records its initiator immediately and other nodes on their first audit notification.
Each recorded node sends that round's notification on all outgoing links in destination order.
Audit IDs are unique per run and use 1–48 ASCII letters, digits, underscores or hyphens.
The initial total is 1,000,000,000,000 units, split equally with remainder to the lowest IDs.
Spending debits on send and credits on arrival. Amounts are positive unsigned 64-bit
integers. Insufficient funds leave balances unchanged and increment the rejection count.

Resources are unsigned 32-bit numbers scoped by home. The oldest delivered request still in the queue
at a home holds the resource, with later arrivals queued. An unlock releases or cancels the
issuer's request and hands ownership to the next queued request on delivery.
Duplicate lock requests and unlocks without a current local claim are no-ops.
A new claim takes the ordinal of its LOCK input. A release names that same claim generation.

## Output
Output is one JSON object with `total_balance`, `final_balances`, `rejected_transfers` and
`snapshots` in initiation order. Invalid input exits 2 with a diagnostic and no JSON.
Each snapshot has `id`, `nodes` (by node ID), `in_transit`, `total` and `deadlock`.
Each node reports `balance`, `claims` as [home, resource, generation] sorted by home
and resource, and `locks` sorted by resource as [resource, [owner, generation], waiters].
Waiters are [node, generation] pairs in arrival order. Empty resources are omitted.
Each `in_transit` entry has `from`, `to`, `messages`. Links appear in (from, to) order,
including empty ones. Messages are [XFER, ordinal, amount] or [LOCK/UNLOCK, ordinal,
resource, generation], in channel order. Ordinals start at 1 and count every timed input.
These messages have been sent but not received in the recorded cut. Audit traffic is omitted.
Snapshot `total` is recorded balances plus amounts of all recorded transfers.
A deadlock edge runs from a queued claimant to the holder when both generations are
still live in the recorded claimant states. Pending releases/cancellations can clear
a dependency even when the resource home still displays its old queue.
`deadlock` is the numerically lexicographically smallest simple directed cycle with its
first node repeated at the end, or an empty array. A cycle starts at its smallest node.

## Benchmark
`bench` replays 120,000 transfers over 32 nodes with lock traffic and 60 overlapping audits.
It reports conservation, true and ghost cycles, peak overlap, contention and channel counts,
a deterministic digest, elapsed seconds and peak resident bytes. Targets are 60 preserved
totals, zero ghost cycles, at most 0.65 seconds and at most 64 MiB peak RSS.
