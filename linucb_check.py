"""Replay a stream of recommendations and observed rewards."""

import argparse
import json
import math
from pathlib import Path


def failure(code, event=None):
    return {"error": {"code": code, "event": event}}


def display(number):
    return round(number, 8) or 0.0


class Preview:
    def __init__(self, arms, alpha):
        self.rewards = {arm: [] for arm in arms}
        self.alpha = alpha
        self.latest = None
        self.count = 0
        self.reward_sum = 0.0

    def diagnostics(self):
        mean = display(self.reward_sum / self.count) if self.count else None
        return {"feedback_count": self.count, "mean_reward": mean}

    def decide(self, event):
        scores = {}
        features = event["features"]
        for arm_id, rewards in self.rewards.items():
            feature = features.get(arm_id, {})
            if not isinstance(feature, dict):
                raise ValueError("expected a feature object")
            x = feature.get("x", [])
            mean = sum(rewards) / len(rewards) if rewards else 0.0
            spread = math.sqrt(sum(value * value for value in x))
            scores[arm_id] = mean + self.alpha * spread
        chosen = min(scores, key=lambda arm_id: (-scores[arm_id], arm_id))
        self.latest = chosen
        return {
            "arm_id": chosen,
            "scores": {arm_id: display(score) for arm_id, score in scores.items()},
        }

    def feedback(self, event):
        if self.latest is None:
            raise ValueError("an observation needs a recommendation")
        reward = float(event["reward"])
        self.rewards[self.latest].append(reward)
        self.count += 1
        self.reward_sum += reward
        return {}

    def step(self, event):
        kind = event["type"]
        if kind == "decide":
            row = self.decide(event)
        elif kind == "feedback":
            row = self.feedback(event)
        else:
            raise ValueError(kind)
        return {"decision_id": event["decision_id"], **row, **self.diagnostics()}


def replay(config):
    if not isinstance(config, dict) or config.get("mode") != "disjoint":
        return failure("BAD_CONFIG")
    try:
        preview = Preview(config["arms"], config["alpha"])
        events = config["events"]
    except (KeyError, TypeError):
        return failure("BAD_CONFIG")
    steps = []
    for index, event in enumerate(events):
        try:
            steps.append(preview.step(event))
        except (KeyError, TypeError, ValueError, OverflowError):
            return failure("BAD_EVENT", index)
    return {"steps": steps, **preview.diagnostics()}


def main():
    parser = argparse.ArgumentParser(description="Preview a recommendation event log.")
    parser.add_argument("fixture", type=Path)
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args()
    try:
        config = json.loads(args.fixture.read_text(encoding="utf-8"))
    except (OSError, ValueError, RecursionError):
        result = failure("BAD_FIXTURE")
    else:
        result = replay(config)
    try:
        output = json.dumps(result, ensure_ascii=True, allow_nan=False)
    except ValueError:
        result = failure("BAD_CONFIG")
        output = json.dumps(result)
    print(output)
    return int("error" in result)


if __name__ == "__main__":
    raise SystemExit(main())
