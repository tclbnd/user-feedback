# rcspgraph

rcspgraph reads a mutable directed multigraph and answers two-budget path queries.
It uses C++17 and the standard library. The tests use Python 3.

## Build and run

- `make all` builds the release executable.
- `./rcspgraph run <ops.txt>` replays an operation file from start to finish.
- `make test` runs the repository tests. `make asan` runs AddressSanitizer and UBSan.
- `./rcspgraph bench` runs the deterministic performance workload.
- `make clean` removes build products.

## Operations

The first command must be `GRAPH n` with `1 <= n <= 2147483647`.
Vertices are numbered from zero through `n - 1`. No edges are present at creation.
Blank lines and everything after a `#` on a line are ignored.
The numeric arguments are unsigned decimal integers.

| Command | Effect |
| --- | --- |
| `ADD_EDGE id from to cost res1 res2` | Adds a directed edge under a free ID. |
| `UPDATE_EDGE id cost res1 res2` | Replaces all three weights of a live edge. |
| `DEL_EDGE id` | Removes the live edge with this ID. |
| `QUERY_RCSP src dst max_res1 max_res2` | Finds the best feasible path. |
| `QUERY_FRONTIER src dst max_res1 max_res2` | Lists distinct nondominated feasible triples. |

IDs are unsigned 64-bit integers. A deleted ID can be reused with different endpoints.
Self-loops and parallel edges are legal. Each weight lies in `[0, 4294967295]`.
Budgets lie in `[0, 9223372036854775807]` and include equality.
A path never repeats a vertex. The path from a vertex to itself has zero edges.
Resource use and cost are sums of the selected edge weights, held in 64 bits.
A query observes all edits that precede it in the file.

## Output

Only queries write to stdout. Each query produces one JSON object on its own line.
A selected path orders candidates by cost, then res1, then res2, then lexicographically
by the numeric vertex sequence. Parallel edges can yield the same vertex sequence.

    {"op":"rcsp","found":true,"cost":7,"res1":2,"res2":4,"path":[0,1,3]}
    {"op":"rcsp","found":false}
    {"op":"frontier","frontier":[[7,2,4],[9,1,4]]}

A frontier is sorted lexicographically by the three numbers. A triple is dominated
if another feasible triple is at most as large in every coordinate and smaller in one.
An empty frontier is `[]`. Mutations produce no output. Invalid input exits 2 with a
diagnostic on stderr. Previously emitted rows are kept.

## Performance workload

The workload starts with 20,000 vertices and 80,000 edges, interleaves 2,000 edits
with 400 path queries and 200 frontier queries, and emits a single JSON object.
`ok` requires every row to agree with the workload oracle, including vertex sequences.
`seconds` covers graph loading, mutations, solver calls, and oracle comparisons.
The release targets are at most 0.65 seconds and 64 MiB peak process RSS.
Try `./rcspgraph run examples/routes.ops` for a smaller replay.
