# Byte-key index

The index stores signed 64-bit values under arbitrary byte strings.
A shorter key and any longer keys that start with it have independent values.
An empty key and an embedded zero byte represent different inputs.

## Build

Use a C++17 compiler, Make and Python 3. The executable uses the standard library.
`make` builds the release executable and `make test` runs the basic checks.
`make asan` builds and exercises the address and undefined-behavior diagnostics.

## Run

`./artree run case.txt` starts with an empty index and reads one command per line.
Blank lines and lines whose first token starts with `#` are ignored.
Keys use pairs of hexadecimal digits. A single dash encodes the empty key.
Hex input is case-insensitive. Output keys use lowercase digits.
Values are decimal signed 64-bit integers, with an optional minus sign.

| Command | Output |
| --- | --- |
| `PUT key value` | `OK` after inserting or replacing the value |
| `GET key` | `VALUE value` for an exact match, or `MISSING` |
| `DEL key` | `DELETED` if the exact key existed, or `MISSING` |
| `SCAN lo hi` | `ROWS` followed by zero or more space-separated `key=value` pairs |
| `STATS` | `STATS n4 n16 n48 n256 entries longest` |

A scan includes its lower bound and excludes its upper bound.
Use an asterisk for an unbounded endpoint. Equal or reversed bounds yield no rows.
Order is lexicographic by unsigned byte, with a shorter shared start sorting first.
Each scan corresponds to a single point during the operation, including across byte ranges.
Statistics give live node counts by child capacity, the number of keys, and the maximum
stored segment length in bytes. The leading routing byte is excluded. Empty counts are zero.

## Parallel cases

Start a block with `PAR`, start each worker's nonempty command list with `THREAD`, and close it with `END`.
Workers share the same index. Their individual commands execute in order.
Responses are emitted after the join in worker declaration order, then in command order.
The next command starts after the whole block completes. Use statistics outside blocks.
Invalid syntax or an unreadable case exits with code 2 and a diagnostic on standard error.

## Benchmark

`./artree bench` uses four writer and four reader threads, each completing 31,250 operations.
The workload mixes inserts, deletes, and bounded scans on keys with a long shared start.
Writer lanes repeatedly add and remove keys while readers verify scan results.
One JSON line reports `ok`, `writers`, `readers`, `ops`, and elapsed `seconds`.
Time covers the threaded workload. A release run must finish within 0.65 seconds
and use at most 64 MiB of externally measured peak resident memory.

## Example

    PUT 6162 7
    PUT 616200 -4
    SCAN 6162 616201
    DEL 6162
    GET 616200

The scan emits `ROWS 6162=7 616200=-4` and the final lookup emits `VALUE -4`.
