"""Replay a recommendation event log with LinUCB.

Implements the two algorithms from Li, Chu, Langford and Schapire,
"A Contextual-Bandit Approach to Personalized News Article
Recommendation" (WWW 2010, arXiv:1003.0146):

* ``disjoint`` mode -- Algorithm 1, LinUCB with disjoint linear models.
  Every arm keeps its own ridge matrix ``A_a`` and vector ``b_a`` over
  the arm-specific feature ``x``.
* ``hybrid`` mode -- Algorithm 2, LinUCB with hybrid linear models.
  Each arm keeps a joint ridge model over the stacked feature
  ``[x; z]`` (arm-specific ``x`` plus the shared channel ``z``), while
  a global ridge model ``(B, c)`` learns the shared coefficient ``beta``
  jointly across arms.

Delayed feedback is attributed to the original decision: the chosen arm
and the feature vectors observed at decision time are stored by
``decision_id`` and used when the feedback event is replayed.

Command line::

    python3 linucb_check.py <fixture.json> [--json]

Only the Python standard library is required at runtime.
"""

import argparse
import json
import math
import sys
from pathlib import Path


DISJOINT = "disjoint"
HYBRID = "hybrid"
MODES = (DISJOINT, HYBRID)

# Documented error codes (see README.md).
BAD_FIXTURE = "BAD_FIXTURE"
BAD_CONFIG = "BAD_CONFIG"
BAD_EVENT = "BAD_EVENT"
BAD_ARMS = "BAD_ARMS"
BAD_FEATURE = "BAD_FEATURE"
BAD_DIMENSION = "BAD_DIMENSION"
BAD_REWARD = "BAD_REWARD"
UNKNOWN_ID = "UNKNOWN_ID"
DUPLICATE_ID = "DUPLICATE_ID"
EXPIRED_ID = "EXPIRED_ID"
NUMERIC_ERROR = "NUMERIC_ERROR"


class ReplayError(Exception):
    """A replay failure carrying an error code and an event index."""

    def __init__(self, code, event=None):
        super().__init__(code)
        self.code = code
        self.event = event


def failure(code, event=None):
    """Build the documented failure envelope."""
    return {"error": {"code": code, "event": event}}


def display(number):
    """Round a number for output with Python ``round`` to 8 decimals.

    ``-0.0`` is normalised to ``0.0`` so that serialised output stays
    stable; the raw (unrounded) value is always used for arm selection.
    """
    return round(number, 8) or 0.0


def is_real_number(value):
    """True for a JSON number (int/float, but not bool)."""
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def is_finite_number(value):
    """True for a finite JSON number; huge ints count as finite reals."""
    if not is_real_number(value):
        return False
    if isinstance(value, float):
        return math.isfinite(value)
    return True  # arbitrary-precision int; float overflow is handled later


def as_float(value):
    """Convert a validated JSON number to a float.

    An integer too large for ``float`` becomes infinity so that the
    numeric guard turns it into ``NUMERIC_ERROR``.
    """
    if isinstance(value, float):
        return value
    try:
        return float(value)
    except OverflowError:
        return math.inf


def solve_linear(matrix, vector):
    """Solve ``matrix @ x = vector`` via Gauss-Jordan elimination.

    Partial pivoting keeps the solve stable for the small ridge matrices
    used by the replay.  Raises :class:`ReplayError` with
    ``NUMERIC_ERROR`` when the system cannot be solved finite.
    """
    n = len(matrix)
    aug = [list(matrix[i]) + [vector[i]] for i in range(n)]
    for col in range(n):
        pivot = col
        best = abs(aug[col][col])
        for row in range(col + 1, n):
            candidate = abs(aug[row][col])
            if candidate > best:
                best = candidate
                pivot = row
        if best == 0.0 or not math.isfinite(best):
            raise ReplayError(NUMERIC_ERROR)
        if pivot != col:
            aug[col], aug[pivot] = aug[pivot], aug[col]
        pivot_value = aug[col][col]
        for j in range(col, n + 1):
            aug[col][j] /= pivot_value
        for row in range(n):
            if row == col:
                continue
            factor = aug[row][col]
            if factor == 0.0:
                continue
            for j in range(col, n + 1):
                aug[row][j] -= factor * aug[col][j]
    result = [aug[i][n] for i in range(n)]
    if not all(math.isfinite(value) for value in result):
        raise ReplayError(NUMERIC_ERROR)
    return result


def quadratic_inverse(matrix, vector):
    """Return ``vector^T matrix^{-1} vector`` without forming inverse."""
    solved = solve_linear(matrix, vector)
    return sum(vector[i] * solved[i] for i in range(len(vector)))


def add_outer_product(matrix, vector):
    """Accumulate ``matrix += vector @ vector^T`` in place."""
    n = len(vector)
    for i in range(n):
        vi = vector[i]
        row = matrix[i]
        for j in range(n):
            row[j] += vi * vector[j]


def add_scaled_vector(target, vector, scale):
    """Accumulate ``target += scale * vector`` in place."""
    for i in range(len(vector)):
        target[i] += scale * vector[i]


def validate_config(config):
    """Validate the top-level fixture configuration.

    Configuration problems are reported with ``event=None`` and a
    ``BAD_CONFIG`` code (``BAD_FIXTURE`` covers unreadable files and
    invalid JSON, handled by the CLI entry point).
    """
    if not isinstance(config, dict):
        raise ReplayError(BAD_CONFIG)

    mode = config.get("mode")
    if mode not in MODES:
        raise ReplayError(BAD_CONFIG)

    arms = config.get("arms")
    if not isinstance(arms, list) or not arms:
        raise ReplayError(BAD_CONFIG)
    if any(not isinstance(arm, str) for arm in arms):
        raise ReplayError(BAD_CONFIG)
    if len(set(arms)) != len(arms):
        raise ReplayError(BAD_CONFIG)

    dimension = config.get("d")
    if type(dimension) is not int or dimension <= 0:
        raise ReplayError(BAD_CONFIG)

    if mode == HYBRID:
        shared_dimension = config.get("k")
        if type(shared_dimension) is not int or shared_dimension <= 0:
            raise ReplayError(BAD_CONFIG)
    else:
        shared_dimension = config.get("k", 0)
        if type(shared_dimension) is not int or shared_dimension != 0:
            raise ReplayError(BAD_CONFIG)

    ridge = config.get("lambda")
    if not is_finite_number(ridge) or ridge <= 0:
        raise ReplayError(BAD_CONFIG)

    exploration = config.get("alpha")
    if not is_finite_number(exploration) or exploration < 0:
        raise ReplayError(BAD_CONFIG)

    ttl = config.get("ttl")
    if ttl is not None and (type(ttl) is not int or ttl < 0):
        raise ReplayError(BAD_CONFIG)

    events = config.get("events")
    if not isinstance(events, list):
        raise ReplayError(BAD_CONFIG)

    return {
        "mode": mode,
        "arms": arms,
        "d": dimension,
        "k": shared_dimension,
        "lambda": ridge,
        "alpha": exploration,
        "ttl": ttl,
        "events": events,
    }


def validate_vector(feature, key, expected_length, index):
    """Validate one ``x``/``z`` vector of an arm feature object."""
    vector = feature.get(key)
    if not isinstance(vector, list):
        raise ReplayError(BAD_DIMENSION, index)
    if len(vector) != expected_length:
        raise ReplayError(BAD_DIMENSION, index)
    for component in vector:
        # Booleans are not accepted as numeric feature components.
        if isinstance(component, bool) or not is_real_number(component):
            raise ReplayError(BAD_FEATURE, index)
        if isinstance(component, float) and not math.isfinite(component):
            raise ReplayError(BAD_FEATURE, index)


def validate_event(event, index, arm_set, d, k):
    """Validate a single event in array order.

    Returns ``(decision_id, kind)``.  Event-local problems carry the
    zero-based event index.
    """
    if not isinstance(event, dict):
        raise ReplayError(BAD_EVENT, index)

    decision_id = event.get("decision_id")
    if not isinstance(decision_id, str) or decision_id == "":
        raise ReplayError(BAD_EVENT, index)

    kind = event.get("type")
    if kind not in ("decide", "feedback"):
        raise ReplayError(BAD_EVENT, index)

    if kind == "decide":
        eligible = event.get("eligible_arms")
        if not isinstance(eligible, list) or not eligible:
            raise ReplayError(BAD_ARMS, index)
        if any(not isinstance(arm, str) for arm in eligible):
            raise ReplayError(BAD_ARMS, index)
        if len(set(eligible)) != len(eligible):
            raise ReplayError(BAD_ARMS, index)
        if any(arm not in arm_set for arm in eligible):
            raise ReplayError(BAD_ARMS, index)

        features = event.get("features")
        if not isinstance(features, dict):
            raise ReplayError(BAD_FEATURE, index)

        for arm in eligible:
            feature = features.get(arm)
            if not isinstance(feature, dict):
                # Missing feature mapping entry or non-object feature.
                raise ReplayError(BAD_FEATURE, index)
            validate_vector(feature, "x", d, index)
            if k > 0:
                validate_vector(feature, "z", k, index)
            elif "z" in feature:
                # Disjoint mode has k == 0; an explicit z must be empty.
                validate_vector(feature, "z", 0, index)
    else:
        reward = event.get("reward")
        if not is_finite_number(reward) or isinstance(reward, bool):
            raise ReplayError(BAD_REWARD, index)

    return decision_id, kind


class LinUCBReplayer:
    """Stateful LinUCB replay over the validated event stream."""

    def __init__(self, config):
        self.mode = config["mode"]
        self.arms = list(config["arms"])
        self.arm_set = set(self.arms)
        self.d = config["d"]
        self.k = config["k"]
        self.alpha = as_float(config["alpha"])
        self.ridge = as_float(config["lambda"])
        self.ttl = config["ttl"]

        self.feedback_count = 0
        self.reward_sum = 0.0

        # Algorithm 1: per-arm d x d ridge matrix / d vector.
        # Algorithm 2: per-arm (d+k) x (d+k) ridge matrix over the
        # stacked [x; z] context, plus the shared k x k model (B, c).
        arm_dimension = self.d + self.k
        self.A = {
            arm: self._identity(self.ridge, arm_dimension) for arm in self.arms
        }
        self.b = {arm: [0.0] * arm_dimension for arm in self.arms}
        if self.mode == HYBRID:
            self.B = self._identity(self.ridge, self.k)
            self.c = [0.0] * self.k
        else:
            self.B = None
            self.c = None

        # decision_id -> {"index", "arm", "x", optional "z"}
        self.decisions = {}

    @staticmethod
    def _identity(scale, size):
        return [
            [scale if row == col else 0.0 for col in range(size)]
            for row in range(size)
        ]

    def diagnostics(self):
        mean = (
            display(self.reward_sum / self.feedback_count)
            if self.feedback_count
            else None
        )
        return {"feedback_count": self.feedback_count, "mean_reward": mean}

    def _check_finite_matrix(self, matrix, index):
        for row in matrix:
            for value in row:
                if not math.isfinite(value):
                    raise ReplayError(NUMERIC_ERROR, index)

    def _check_finite_vector(self, vector, index):
        for value in vector:
            if not math.isfinite(value):
                raise ReplayError(NUMERIC_ERROR, index)

    def score_candidates(self, event, index):
        """Compute raw LinUCB scores for every eligible arm.

        Selection uses these unrounded scores; the returned mapping is
        rounded for output only.
        """
        eligible = event["eligible_arms"]
        features = event["features"]

        if self.mode == HYBRID:
            shared_theta = solve_linear(self.B, self.c)
        else:
            shared_theta = None

        raw_scores = {}
        for arm in eligible:
            feature = features[arm]
            x = [as_float(component) for component in feature["x"]]

            if self.mode == HYBRID:
                z = [as_float(component) for component in feature["z"]]
                joint_theta = solve_linear(self.A[arm], self.b[arm])
                arm_theta = joint_theta[: self.d]
                point = sum(
                    x[i] * arm_theta[i] for i in range(self.d)
                ) + sum(z[i] * shared_theta[i] for i in range(self.k))
                stacked = x + z
                variance = quadratic_inverse(self.A[arm], stacked)
            else:
                theta = solve_linear(self.A[arm], self.b[arm])
                point = sum(x[i] * theta[i] for i in range(self.d))
                variance = quadratic_inverse(self.A[arm], x)

            if not math.isfinite(variance):
                raise ReplayError(NUMERIC_ERROR, index)
            # The ridge matrices are positive definite; a tiny negative
            # value can only be floating-point roundoff.
            radius = math.sqrt(max(0.0, variance))
            score = point + self.alpha * radius
            if not math.isfinite(score):
                raise ReplayError(NUMERIC_ERROR, index)
            raw_scores[arm] = score

        # Unrounded comparison; exact score ties break by arm_id ascending.
        chosen = min(eligible, key=lambda arm: (-raw_scores[arm], arm))
        scores = {arm: display(raw_scores[arm]) for arm in eligible}
        return chosen, scores

    def decide(self, index, event):
        decision_id = event["decision_id"]
        chosen, scores = self.score_candidates(event, index)

        # Preserve the exact context used for this decision so that a
        # reward arriving after later requests updates the right model
        # with the original features.
        chosen_feature = event["features"][chosen]
        record = {
            "index": index,
            "arm": chosen,
            "x": [as_float(v) for v in chosen_feature["x"]],
        }
        if self.mode == HYBRID:
            record["z"] = [as_float(v) for v in chosen_feature["z"]]
        self.decisions[decision_id] = record
        return {"arm_id": chosen, "scores": scores}

    def feedback(self, index, event):
        decision_id = event["decision_id"]
        reward = as_float(event["reward"])

        record = self.decisions.get(decision_id)
        if record is None:
            raise ReplayError(UNKNOWN_ID, index)

        if self.ttl is not None and index - record["index"] > self.ttl:
            raise ReplayError(EXPIRED_ID, index)

        arm = record["arm"]
        x = record["x"]

        if self.mode == DISJOINT:
            add_outer_product(self.A[arm], x)
            add_scaled_vector(self.b[arm], x, reward)
            self._check_finite_matrix(self.A[arm], index)
            self._check_finite_vector(self.b[arm], index)
        else:
            z = record["z"]
            stacked = x + z
            # Arm-specific joint model over [x; z].
            add_outer_product(self.A[arm], stacked)
            add_scaled_vector(self.b[arm], stacked, reward)
            # Shared model pools the shared channel across decisions.
            add_outer_product(self.B, z)
            add_scaled_vector(self.c, z, reward)
            self._check_finite_matrix(self.A[arm], index)
            self._check_finite_vector(self.b[arm], index)
            self._check_finite_matrix(self.B, index)
            self._check_finite_vector(self.c, index)

        self.feedback_count += 1
        self.reward_sum += reward
        if not math.isfinite(self.reward_sum):
            raise ReplayError(NUMERIC_ERROR, index)

    def step(self, index, event):
        decision_id = event["decision_id"]
        kind = event["type"]
        if kind == "decide":
            if decision_id in self.decisions:
                raise ReplayError(DUPLICATE_ID, index)
            row = self.decide(index, event)
        else:
            self.feedback(index, event)
            row = {}
        return {
            "decision_id": decision_id,
            **row,
            **self.diagnostics(),
        }


def replay(config):
    """Replay a parsed fixture configuration.

    Returns the success payload (``steps``, ``feedback_count``,
    ``mean_reward``) or the ``{"error": {...}}`` envelope.
    """
    try:
        validated = validate_config(config)
    except ReplayError as exc:
        return failure(exc.code, exc.event)

    player = LinUCBReplayer(validated)
    steps = []
    for index, event in enumerate(validated["events"]):
        try:
            validate_event(
                event, index, player.arm_set, player.d, player.k
            )
            steps.append(player.step(index, event))
        except ReplayError as exc:
            event_index = exc.event if exc.event is not None else index
            return failure(exc.code, event_index)
        except Exception:  # guarantee the documented error envelope
            return failure(BAD_EVENT, index)

    return {"steps": steps, **player.diagnostics()}


def main(argv=None):
    parser = argparse.ArgumentParser(
        description="Replay a recommendation event log with LinUCB."
    )
    parser.add_argument("fixture", type=Path, help="UTF-8 JSON fixture file")
    parser.add_argument(
        "--json",
        action="store_true",
        help="emit JSON output (the default and only output format)",
    )
    args = parser.parse_args(argv)

    try:
        config = json.loads(args.fixture.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, ValueError, RecursionError):
        result = failure(BAD_FIXTURE)
    else:
        result = replay(config)

    try:
        output = json.dumps(result, ensure_ascii=True, allow_nan=False)
    except ValueError:
        # Defensive: every produced number is finite after validation.
        result = failure(NUMERIC_ERROR)
        output = json.dumps(result, ensure_ascii=True)

    sys.stdout.write(output + "\n")
    return 1 if "error" in result else 0


if __name__ == "__main__":
    raise SystemExit(main())
