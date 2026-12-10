# mincostflow

Compute exact integral routing plans for a directed graph with signed prices.
The graph and its terminal quotas can change between queries in one operation file.
Build with a C++17 compiler supporting 128-bit integers and run `make test`.

## Commands

- `./mincostflow run ops.txt` replays the operations in input order.
- `./mincostflow bench` builds and exercises the deterministic workload below.
- `make asan` runs the address and undefined-behavior sanitizer tests.

## Operations

Use one command per line. Blank lines and text after `#` are ignored.
The first command is `NODES n` with 1–200000 vertices numbered from 0.
The graph may contain up to one million active edges.
Edge IDs, bounds and terminal quotas are nonnegative signed 64-bit integers.
Unit costs span the full signed 64-bit range. Parallel edges and self-loops are valid.

| Command | Effect |
| --- | --- |
| `ADD id u v lower upper unit_cost` | Register a directed edge with an unused ID. |
| `CAP id lower upper` | Change both bounds of an existing edge. |
| `COST id unit_cost` | Change the price of an existing edge. |
| `DEL id` | Remove an edge. Its ID can be reused. |
| `SOURCE u quota`, `SINK v quota` | Set or replace a terminal quota. |
| `UNSOURCE u`, `UNSINK v` | Remove an existing terminal of that role. |
| `MAX s t` | Maximize nonnegative net transfer from s to t, then minimize total cost. |
| `TARGET s t target_flow` | Minimize cost at exactly the requested net transfer. |
| `MAX`, `TARGET target_flow` | Use all configured sources and sinks with their quotas. |

Single-pair queries use distinct vertices and ignore configured quotas.
If both roles include a vertex, dispatch and receipt there may match without using an edge.
The target is an unsigned decimal integer in the range zero through 2^120 − 1.
A lower bound above its upper bound makes queries infeasible until the graph changes.
Bad syntax, unknown IDs or terminals in edits, and invalid node indices exit with code 2.
An infeasible query leaves the graph available for the next operation.

## Output

Every query prints one JSON object. Infeasibility prints `{"feasible":false}`.
A feasible result has `feasible`, `flow`, `cost` and `edge_flows`.
The last field contains one pair `[id, amount]` per active edge in ascending ID order.
Configured queries also report `sources` and `sinks` as `[vertex, amount]` pairs in vertex order.
Those lists include zero amounts and their separate sums each equal `flow`.
Flow balances by vertex against the stated injections and withdrawals.
The objective is the sum of amount times unit cost on every edge, including circulations.
At optimum no capacity remains along a negative-cost residual cycle, including disconnected components.
All values are exact JSON integers. Ties can use any optimal allocation.

## Workload

The benchmark uses 8000 vertices and 32000 directed edges with lower bounds and signed prices.
It solves the initial graph and re-solves it after each of 120 price changes on usable routes.
It prints `ok`, `nodes`, `edges`, `updates`, `checksum` and elapsed `seconds`.
The checksum folds the cost then the flow of each solve using the 64-bit recurrence
`state = (state * 1099511628211) XOR value`, starting with zero.
The release workload must complete in at most 0.65 seconds and use at most 64 MiB peak RSS.

Try `./mincostflow run examples/routes.ops` for a complete operation stream.
