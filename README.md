# pikevm

A C++17 command-line regular-expression search tool for byte streams.
Each case searches one rule and reports its first leftmost match.

## Build and run

    make
    ./pikevm run case.txt
    ./pikevm bench
    make test
    make asan

Python 3 runs the command-line tests. The executable uses the C++ standard library.

## Input

A file contains zero or more cases. Each starts with P, has zero or more F
records, and ends with E. P holds the pattern and F supplies one fragment.
Data follows a single space as pairs of hex digits. An omitted value is empty.
Both hex cases and LF or CRLF are accepted. Blank lines are ignored.
This example searches for (ab) in a stream split between a and b.

    P 28616229
    F 61
    F 62
    E

## Output

Print one JSON value per case. An array contains the whole match followed by
each numbered group in opening-parenthesis order. The example prints [[0,2],[0,2]].
Offsets are zero-based bytes and the end is exclusive.
A group that did not participate is [-1,-1]. A participating empty group is [k,k].
Print null when no match exists. Invalid records or patterns exit with status 2
and a message on stderr. Results already produced by earlier cases are retained.

## Matching

Patterns support concatenation, written-order alternatives (including empty
ones), numbered groups (...), and unnumbered groups (?:...).
Repetition accepts *, +, ?, {m}, {m,n}, and {m,}. A following ? prefers fewer
iterations. Try more or fewer only as needed to complete the rest of the rule.
Choose the earliest start, then use alternative and repetition order together.
A group reports its latest participation on the chosen path. A later iteration
that skips a group leaves its earlier participation in place.
An empty iteration counts towards the minimum. Once the minimum is met, an
empty iteration ends that repetition along the current path. Failed alternatives
do not contribute any group spans.
Classes support lists, inclusive ranges and negation. A dot excludes LF.
Escapes include \xHH, \n, \r, \t, \d, \w, \s, their uppercase class complements,
and escaped punctuation. Shorthands are ASCII and the input can be any bytes.
Anchors ^ and $ refer to the absolute beginning and end. Fragment edges have
no meaning, even when the final data byte is LF or a fragment has zero bytes.
Patterns are limited to 16384 bytes, 64 groups, 128 nested parentheses and
count bounds of 1000. Expanded rules exceeding the program limits are rejected.

## Benchmark

The command checks two pathological repetitions and four rules over a shared
4 MiB stream. Its JSON includes ok, seconds, pathological, bytes, rules and matches.
The release run must finish in 0.65 seconds with peak RSS at most 48 MiB.
