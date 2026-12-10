# wasmvm

A C++17 command-line interpreter for a small typed instruction format. Runtime code uses only the standard library.
Build with `make all`. Run `./wasmvm run <case.txt>` or `./wasmvm bench`.
`make test` runs smoke tests. `make asan` runs AddressSanitizer and UndefinedBehaviorSanitizer tests.

## Input

One directive or instruction per line. Whitespace separates tokens and `#` starts a comment.
A type list is one or more of `i32 i64 f64`, separated by spaces, or `-` for an empty list.
`func NAME INPUTS -> OUTPUTS [locals TYPES]` starts a function and `endfunc` closes it.
Local indices are zero-based. Parameters come first, and additional locals start at zero.
`run NAME BUDGET [ARG ...]` schedules a top-level call with unsigned 64-bit budget and typed argument literals.
All functions and calls are validated before the first execution. Runs share one memory instance and execute in file order.
`memory INITIAL MAX` sets pages of 65,536 bytes, with `0 <= INITIAL <= MAX <= 256`. The default is zero pages.
`depth LIMIT` bounds active functions including the entry, defaults to 64, and accepts 1 through 256.
`watch ADDRESS ...` selects unsigned 32-bit byte addresses for inspection after each run, preserving order and duplicates.
Memory and depth declarations are each optional and may appear once. A case must contain at least one run.

```text
func square i32 -> i32
  local.get 0
  local.get 0
  i32.mul
endfunc
run square 4 7
```

## Instruction and execution rules

- `T.const VALUE` pushes a signed decimal integer or finite decimal floating-point literal.
- `local.get N` reads a local. `local.set N` consumes its new value. `local.tee N` assigns and retains it. `drop` consumes any value.
- `T.add`, `T.sub`, `T.mul` use two operands of type T. Integer results wrap at their bit width.
- Integers support signed `T.div_s` and `T.lt_s`, and unary `T.eqz`. Floats support `f64.div` and `f64.lt`. All types support `T.eq`. Comparisons return i32.
- `block`, `loop` and `if` accept optional `INPUTS -> OUTPUTS` lists. Omitted lists are empty. `end` closes each of these instructions.
- `if` consumes the i32 condition above its inputs. Both arms start with the declared inputs and must yield exactly the declared outputs. Omitting `else` requires identical inputs and outputs.
- `br D`, `br_if D` and `br_table D... DEFAULT` use zero-based relative label depths, innermost first, including the function label. A loop label takes inputs; other labels take outputs.
- `br_if` consumes its i32 condition and retains the payload on fallthrough. `br_table` consumes an unsigned i32 selector and uses the default for every out-of-range index. All targets must have identical payload types.
- `call NAME` consumes the callee's arguments and yields its results. Calls can refer forward and recurse. `return` leaves the current function with its declared results.
- After `br`, `br_table`, `return` or `unreachable`, validation can supply missing operands at the current region's floor. Explicit values still obey their types, excess values fail at exits, and newly opened regions are checked independently.
- `T.load OFFSET` consumes an i32 base; `T.store OFFSET` consumes a base under its value. Access is little-endian, four bytes for i32 and eight for i64/f64. The base and offset are unsigned 32-bit values.
- Accesses check address sum overflow, the full installed byte range, then natural alignment, in that order. `memory.size` returns pages. `memory.grow` consumes an unsigned i32 delta, returns the old size, or yields i32 minus one at the limit. New bytes are zero.
- Each reached instruction, including `nop`, a reached marker and an instruction that traps, costs one. Execution stops before the next instruction when no units remain. A return using the final available unit succeeds.
- A false condition jumps past `else` or to `end`. A reached `else` jumps to `end`. A loop back edge resumes after its opener. A taken exit skips the target end marker. A function fallthrough charges `endfunc`.
- A successful run persists memory writes and growth. A trapped run restores the pre-run bytes and page count, including writes in callees. Reported usage includes all dispatched instructions before the trap.

## Output

One JSON object per run with `status` (`ok` or `trap`), `gas` (units used), `pages`, `values`, and `bytes` (ordered watch values or null outside current pages).
Values are pairs of type and a string representation, including signed decimal integers and float strings such as `-0`, `inf`, `-inf` or `nan`. Traps return no values.
The trap `code` is one of `unreachable`, `div_zero`, `div_overflow`, `memory_overflow`, `memory_range`, `memory_alignment`, `call_depth` or `out_of_gas`.
Valid cases exit zero, including trapped runs. Invalid cases emit only `{"status":"invalid","line":N,"code":"..."}` and exit two. Missing input paths use line zero.
`bench` reports `ok`, `cases`, `correct`, `validated`, `rejected`, `invocations`, `traps` and `seconds`. All 150 cases must match within 0.60 seconds and peak RSS must stay within 48 MiB.
