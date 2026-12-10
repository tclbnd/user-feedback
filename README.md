# egraph

A C++17 command-line optimizer for unsigned 64-bit algebraic expressions.
Build with `make`. Run the public checks with `make test` and `make asan`.

## Commands

- `./egraph run <spec.txt>` optimizes every expression in an input specification.
- `./egraph bench` runs 150 nested arithmetic and bitwise expressions under 30 rule declarations.
- `make asan` builds with AddressSanitizer and UndefinedBehaviorSanitizer and runs smoke checks.

## Specification

Input is UTF-8 with one directive per line. A hash begins a comment.
Each `expr TERM` specifies an expression. All expressions share the same rule set and term space.
A term is a decimal uint64 literal, a symbol, or a parenthesized operator followed by operands.
Decimal literals render without leading zeroes. Symbols match `[A-Za-z_][A-Za-z0-9_.-]{0,63}`.
An application takes 1–32 operands. Built-in operators have their declared arities.

```text
limit 4096
cost mul 8
rule (add ?x ?y) <-> (add ?y ?x)
rule (mul ?x 2) <-> (shl ?x 1)
rule (udiv ?x ?x) -> 1 when (nonzero ?x)
expr (add (mul k 2) 0)
```

- `cost SYMBOL N` sets a positive 1–1000000 unit cost for that spelling, with a default of 1.
- Each appearance in the emitted tree contributes its own cost, even for repeated operands.
- `rule TERM -> TERM` adds one direction. `<->` adds both directions.
- Metavariables start with `?`. Every replacement or guard variable must be bound by the matching side in each direction.
- A repeated metavariable requires equivalent operands. `when` accepts `(const ?v)`, `(zero ?v)`, and `(nonzero ?v)`, joined by `and`.
- A guard uses a known literal value for its operand. Sampled values never establish a guard.
- `limit N` sets the node allocation budget from 1 to 20000. The default is 4096.
- Sharing exact terms saves allocations. Nodes that later become redundant still count. An over-budget replacement is skipped in full.
- Inputs allow 150 expressions, 256 directed rules, 16 metavariables per rule and 255 nested applications.
- The spec is at most 2 MiB. Each rule side has at most 512 terms, each input tree 20000, and each emitted expression 4 MiB.

## Semantics

`add`, `sub`, `mul`, `shl`, `lshr`, `and`, `or`, `xor`, `udiv` and `urem` are binary. `not` is unary.
Arithmetic wraps modulo 2^64. Right shifts are logical and both shifts mask the count by 63.
Unsigned division and remainder return zero when the divisor is zero.
Built-in expressions with known constant operands have their evaluated literal available as a choice.
Other operator names act as deterministic opaque functions of the name, arity and argument words.
The caller supplies sound rules. Each output is checked against its input at 24 deterministic assignments.
The assignments include zero, one, all bits set, the high bit alone and independently seeded variable values.

## Output

`run` writes one JSON object with `status`, allocated `nodes` and a `results` array in input order.
Each result includes the canonical `expression`, total `cost`, `equivalent` and the number of `samples`.
Use one space between tokens. Among finite trees of minimum total cost, select the bytewise smallest spelling.
`saturated` means every applicable replacement fit. `node_limit` reports the best result under the budget.
Invalid input, over-budget initial terms and observed semantic mismatches exit 2 with a diagnostic on stderr.

`bench` prints JSON with `cases`, `rules`, `equivalent`, `optimal`, `saturated`, `max_nodes`, `node_limit`, `cost_sum`, `digest`, `seconds` and `peak_rss_bytes`.
The target is 150 equivalent, optimal and saturated results within 0.65 seconds and 64 MiB of peak RSS.
