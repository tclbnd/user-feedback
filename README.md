# loghmm

A C++17 command-line tool for weighted discrete hidden-state sequences.
The executable uses the standard library. Python 3 runs the project tests.

## Commands

    make
    ./loghmm run examples/session.case
    ./loghmm bench
    make test
    make asan
    make clean

## Request

A case is plain whitespace-delimited text. Tokens are case-sensitive.
`ALL` runs the four operations against one request.
Use this order for the header, model and sequence records:

    FORWARD|BACKWARD|VITERBI|BAUM_WELCH|ALL
    N M S R
    N initial probabilities
    N rows of N transition probabilities
    N rows of M emission probabilities
    S records, each containing weight length observations...

`N` is in 1–64, `M` in 1–256, `S` in 1–1024 and `R` in 0–100.
Every sequence is nonempty. Total length is at most 1,000,000 steps.
States and symbols are zero-based. An emitted symbol is in `[0,M)`.
Probabilities are finite in [0,1], with row sums within 1e-12 of one.
Weights are finite in [1e-150,1e150] and are used as supplied.
For BAUM_WELCH or ALL, `R` gives the number of fitting rounds.

## Output

Success writes one JSON object. `sequences` follows input order.
Inference and decoding use the supplied model even when fitting is requested.
FORWARD and ALL give `forward` and `weighted_forward` for every sequence.
BACKWARD and ALL give `backward`, `weighted_backward` and `posterior`.
The posterior has one row per observation and one column per state.
VITERBI and ALL give `path` and its joint log-probability `path_log`.
Equal best paths use the lexicographically smallest state sequence.
All likelihood and path scores use natural logarithms.
A sequence with zero probability has null likelihoods, posterior and path.
If any input sequence is impossible, fitting returns `{"error":"IMPOSSIBLE"}`.
Malformed cases exit 1 with `{"error":"INVALID"}`. Usage errors exit 2.

`fit.model` contains `initial`, `transition` and `emission` in input order.
`fit.history` contains the weighted sum at the input and after every round.
Each update uses the same input model across the batch. Zero support stays zero.
An unvisited row retains its preceding probabilities. A round that would
reduce the objective retains the preceding model and its objective value.

## Benchmark

The built-in batch has 32 states and 200,000 steps across eight sequences.
It measures both inference directions, path decoding and 15 fitting rounds.
The JSON summary includes workload sizes, scores, work counters and seconds.
Forward/backward scores must agree within 1e-11 and posterior sums within 1e-12.
The fitting history must be nondecreasing. Runtime is limited to 0.65 seconds
and peak process RSS to 64 MiB. The sanitizer build must emit no diagnostics.
