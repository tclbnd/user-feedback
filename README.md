# rstartree

A C++17 index for mutable two-dimensional, axis-aligned rectangles.

## Build and run

```sh
make all
./rstartree run ops.txt
make test
make asan
make bench
```

The build uses a C++17 compiler and the tests use Python 3.
The sanitizer target checks ownership through insert, condense, clear, and teardown.

## Operation stream

Whitespace separates tokens. Start with an empty index. Coordinates are finite
binary64 values, with x1 <= x2 and y1 <= y2. Points and lines are valid rectangles.
IDs are signed 64-bit integers and identify records independently of geometry.

| Command | Effect |
| --- | --- |
| `BULK_LOAD n` | Replace the index with the next n records, each written as `id x1 y1 x2 y2`. The last row for a repeated ID wins. Zero clears the index. |
| `INSERT id x1 y1 x2 y2` | Add the rectangle or move the existing record with that ID. |
| `DELETE id` | Remove the record with that ID. A missing ID leaves the index unchanged. |
| `WINDOW x1 y1 x2 y2` | Return IDs in ascending order. Touching at a point or along an edge counts. |
| `KNN qx qy k` | Return at most k records, ordered by ascending squared distance and then ascending ID. Zero returns an empty result. |

Counts are nonnegative. Squared distance uses the displacement to the closest
point of the rectangle. A query point inside it or on its boundary has distance
zero. Ranking uses the exact distance for the parsed coordinates. JSON distance
numbers allow exponents beyond binary64 and hold relative error at most 1e-12.
Invalid input exits with status 2 and writes a diagnostic to stderr.

## Output

Mutations are silent. Each query prints one JSON object in stream order.

```json
{"op":"window","ids":[-2,7],"nodes_visited":1,"nodes_total":1}
{"op":"knn","neighbors":[{"id":7,"dist2":0},{"id":-2,"dist2":4}],"nodes_visited":1,"nodes_total":1}
```

`nodes_total` counts reachable index nodes. The empty index has zero nodes.
`nodes_visited` counts nodes whose entries are examined, once each.
A node rejected by its bound contributes zero. A query with k=0 visits zero nodes.

Use STR packing and R*-tree overflow handling with margin and overlap splits,
forced reinsertion once per level per insertion, and level-preserving condense.
Nearest-neighbor search expands nodes by their distance lower bounds.

## Benchmark

`./rstartree bench` bulk loads 150,000 rectangles from tilted clusters and a sparse
tail, executes 18,000 deletions and 12,000 insertions, then runs 1,000 queries of
each kind. The single summary reports `ok`, `wrong`, workload counts, timing,
peak `rss_mib`, and per-kind and combined node visit ratios.
Each ratio is the mean of `nodes_visited / nodes_total` over its queries.
`seconds` measures the bulk load, mutations, and indexed queries together.
An untimed exhaustive scan compares every answer. A mismatch exits with status 1.
The targets are 100% agreement, each visit ratio <= 0.01, time <= 0.70 s,
peak RSS <= 64 MiB across the process, and zero sanitizer diagnostics.
