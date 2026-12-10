# spgemm

A C++17 command-line engine for sparse matrix multiplication and transposition.
Build with `make` using 64-bit Clang or GCC. Python 3 runs the tests.

## Commands

- `./spgemm run <ops.txt>` reads matrix declarations and executes operations in file order.
- `./spgemm bench` runs the deterministic 20,000 × 20,000 workload with four workers.
- `make test` runs the basic suite. `make asan` checks address and undefined behavior.

## Input

Tokens are separated by whitespace, and a `#` begins a comment through end of line.
A matrix declaration uses four token groups. Line breaks shown here are conventional.

```text
CSR name rows cols nnz
row_ptr[0] ... row_ptr[rows]
col_idx[0] ... col_idx[nnz-1]
values[0] ... values[nnz-1]
```

Row pointers are nondecreasing, start at zero and end at `nnz`.
Rows, columns and column indices are nonnegative signed 32-bit integers.
Column indices are zero-based and may repeat or appear in any order within a row.
Values are finite binary64 numbers written in decimal or hexadecimal notation.
Empty rows, zero dimensions and explicit positive or negative zero are legal.
Repeated coordinates contribute additively. Names contain ASCII letters, digits or underscores.

- `MUL out A B threads` stores `A × B`. Worker count is an integer from 1 through 64.
- `CHAIN_MUL out A B D threads` stores the product of all three matrices.
- `TRANSPOSE out A` stores the transpose of `A`.
- A destination may replace an existing name, including an operand of the operation.

## Output

Each operation writes one JSON object with `op`, `name`, `rows`, `cols`, `nnz`,
`row_ptr`, `col_idx` and `values`. Declarations produce no output.
Every output row has strictly ascending column indices and at most one entry per column.
Products and duplicate sums are evaluated with enough precision to preserve cancellation.
Each output value rounds to binary64, nearest with ties to even. Omit any resulting zero.
The drop tolerance is set to zero. Preserve nonzero subnormal results.
Row pointers describe the compacted output, including repeated pointers for empty rows.
Changing the worker count preserves the numeric result within absolute error `1e-13`.
Invalid input or a result outside finite binary64 range exits 2 with a diagnostic on stderr.

`CHAIN_MUL` adds `order` with value `left` for `(A×B)×D` or `right` for `A×(B×D)`.
For operand dimensions `m×k`, `k×l`, `l×n`, compare `m*k*l + m*l*n` with `k*l*n + m*k*n`.
Choose the smaller cost, then the smaller intermediate dimension product, then prefer left.
Apply the multiplication and rounding contract at each of the two chosen stages.

## Benchmark

The benchmark generates two matrices with a power-law degree tail and dense hotspot rows.
It reports `ok`, `rows`, `inner`, `cols`, `threads`, `a_nnz`, `b_nnz`, `products`, `nnz`,
`max_abs_error`, `seconds` (parallel kernel wall time) and `digest` (canonical CSR checksum).
The checksum folds output rows, output columns, pointers, indices and binary64 bit words in that order.
Start at 14695981039346656037 and for each word apply XOR then multiply by 1099511628211 modulo 2⁶⁴.
A full comparison uses exact scaled integer sums on the benchmark input lattice.
Targets are error ≤ 1e-12, time ≤ 0.65 seconds and process peak RSS ≤ 80 MiB.

Try `./spgemm run examples/reduction.ops` to inspect emitted rows.
