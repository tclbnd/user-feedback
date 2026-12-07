"""Exact absorption and counterfactual attribution for journey count tables."""

from fractions import Fraction


def names(value, minimum, maximum):
    if (not isinstance(value, list) or not minimum <= len(value) <= maximum
            or any(type(name) is not str or not name for name in value)
            or len(set(value)) != len(value)):
        raise ValueError("invalid state names")
    return value


def read(doc):
    if not isinstance(doc, dict):
        raise ValueError("expected an object")
    states = names(doc.get("states"), 2, 24)
    start, success, drop = (doc.get(key) for key in ("start", "success", "drop"))
    if any(value not in states for value in (start, success, drop)) or success == drop:
        raise ValueError("invalid state roles")
    channels = names(doc.get("channels"), 0, len(states) - 2)
    if any(name not in states or name in (start, success, drop) for name in channels):
        raise ValueError("invalid channel")
    edges = doc.get("edges")
    if not isinstance(edges, list) or len(edges) > 512:
        raise ValueError("invalid edges")

    index = {name: i for i, name in enumerate(states)}
    counts = [[0] * len(states) for _ in states]
    absorbing = [i for i, name in enumerate(states) if name in (success, drop)]
    transient = [i for i in range(len(states)) if i not in absorbing]
    for edge in edges:
        if not isinstance(edge, list) or len(edge) != 3:
            raise ValueError("invalid edge")
        source, target, count = edge
        if (source not in states or target not in states or type(count) is not int
                or not 0 <= count <= 10**18):
            raise ValueError("invalid edge values")
        i, j = index[source], index[target]
        if count and i in absorbing and i != j:
            raise ValueError("terminal state cannot depart")
        counts[i][j] = count
    return states, counts, index[start], index[success], index[drop], channels, transient, absorbing


def transition(counts):
    matrix = []
    for i, row in enumerate(counts):
        total = sum(row)
        matrix.append([Fraction(value, total) for value in row] if total else
                      [Fraction(i == j) for j in range(len(row))])
    return matrix


def summarize(matrix, transient, absorbing):
    fundamental = []
    for i in transient:
        visits = [matrix[i][j] + (i == j) for j in transient]
        fundamental.append(visits)
    steps = [sum(row) for row in fundamental]
    variance = [mean * (mean - 1) for mean in steps]
    absorption = [[matrix[i][j] for j in absorbing] for i in transient]
    return fundamental, steps, variance, absorption


def removal_preview(channels, baseline):
    return [dict(channel=channel, conversion=str(baseline), effect="0", share="0")
            for channel in channels]


def encode(matrix):
    return [[str(value) for value in row] for row in matrix]


def evaluate(doc):
    states, counts, start, success, drop, channels, transient, absorbing = read(doc)
    matrix = transition(counts)
    absorbing = [success, drop]
    fundamental, steps, variance, absorption = summarize(matrix, transient, absorbing)
    baseline = absorption[transient.index(start)][0] if start in transient else Fraction(0)
    return dict(transient=[states[i] for i in transient], absorbing=[states[i] for i in absorbing],
                transition=encode(matrix), fundamental=encode(fundamental), steps=list(map(str, steps)),
                variance=list(map(str, variance)), absorption=encode(absorption),
                conversion=str(baseline), removals=removal_preview(channels, baseline))
