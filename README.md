# chaselev

A C++17 task runtime for batches with prerequisites, dynamically issued children and cancellation.

## Build and run

- `make` builds the optimized executable on macOS or Linux.
- `./chaselev run <dag.txt>` executes one submitted graph and prints one JSON object.
- `./chaselev bench` builds and runs the built-in workload.
- `make test` runs the basic checks. `make asan` runs address and undefined-behavior checks.
- `make clean` removes both executables and their symbol bundles.

## Input

Use one directive per line. Blank lines and text from `#` to end of line are ignored.
Numbers are unsigned decimal. Task IDs are unique 32-bit values and values are 64-bit.
References may appear before their task declarations. Zero tasks are allowed.
A batch accepts up to 1,000,000 tasks and 4,000,000 edges.
- `THREADS n` selects 1 to 64 workers and defaults to 8. Use it at most once.
- `TASK id value work [prerequisite ...]` declares a task. Work is 0 to 1,000,000 iterations.
- `FORK parent child` adds a hard gate. Parent success issues the child's work once its other gates clear.
- A child can have at most one fork parent. To join children, declare them as prerequisites of another task.
- `CANCEL id` requests pre-start cancellation. Repeating this directive is harmless.
- `CANCEL controller target [target ...]` adds an ordering gate from the controller to each target.
- A successful controller cancels its targets before releasing any hard gates. A cancelled controller skips its action and releases its ordering gates.
- Cancellation crosses every outgoing hard gate, including fork children and join tasks, and settles each affected task once.
- A hard edge and an ordering edge may share endpoints. Duplicate edges of the same class are invalid.
- `TRACE` may appear once and adds task timing and worker data for inspection.

Submission validates all gates together, including those incident on tasks with pre-start cancellation.
A cycle (including a self-loop) returns `{"error":"cycle"}` and exit status 2 before scheduling.
Malformed directives, duplicate definitions and unknown IDs return `{"error":"invalid"}` and exit status 2.

## Scheduling

Initially ready work enters worker zero in declaration order. After that the worker that opens the last gate publishes the task.
Each worker pushes and pops its own ready tasks at the newest end. An idle worker takes the oldest task from another worker.
The queue grows as needed. A reader may still be using storage from an earlier generation during growth.
Each eligible task executes once. Waiting workers are notified when work arrives or the batch settles.

## Output

`threads` is the configured pool size. `tasks`, `executed` and `cancelled` count submitted and terminal tasks.
`missing` counts unsettled tasks. `duplicate` counts claims beyond the first for each task.
`forked` counts successfully executed fork children. `steals` and `grows` count successful steals and queue growths.
`workers` counts workers that executed at least one task. `peak_rss_bytes` is the process peak resident size.
With tracing enabled, each entry is `[id,start,finish,worker]` for one successful task in declaration order.
Start and finish are zero-based event tickets. Worker IDs are zero-based.
`digest` is a lowercase 16-digit hexadecimal sum of successful contributions modulo 2^64.
For each task start with `mix(value XOR (id * 0x9e3779b97f4a7c15))`.
Each work iteration applies `mix(x + 0x9e3779b97f4a7c15)` to the current contribution.
The mix steps are `x = (x XOR (x >> 30)) * 0xbf58476d1ce4e5b9`, then `x = (x XOR (x >> 27)) * 0x94d049bb133111eb`, then `x XOR (x >> 31)`.
Arithmetic wraps at 64 bits and shifts are unsigned. Cancelled tasks have no contribution.

## Benchmark

The benchmark runs a 300,000-task graph twice using eight workers. The graph has a 256-stage fork spine, skewed branch fanout, diamond joins and a concurrent cancellation controller.
`repeat_digest` reports the second run. `mismatched` counts per-task terminal-state or claim errors across both runs. `stable` requires exact accounting and matching digests.
`seconds` measures from entry into the program through graph construction and both runs, before printing. For a file it measures one run including parsing.
The optimized benchmark requires zero missing, duplicate and mismatched tasks, nonzero steals, a stable digest, at most 0.65 s and at most 64 MiB of peak RSS.
The sanitizer run checks both wraparound with growth and the parallel benchmark for memory and undefined-behavior diagnostics.
