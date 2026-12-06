"""Replay direct transitions between the states in a workflow."""
from dataclasses import dataclass


class ModelError(ValueError):
    pass


@dataclass
class State:
    id: str
    entry: list
    exit: list
    transitions: list


def read_state(row):
    if not isinstance(row, dict) or not isinstance(row.get("id"), str):
        raise ModelError("INVALID_STATE")
    return State(
        row["id"],
        row.get("onEntry", []),
        row.get("onExit", []),
        row.get("transitions", []),
    )


class Workflow:
    def __init__(self, fixture):
        if not isinstance(fixture, dict):
            raise ModelError("INVALID_FIXTURE")
        rows = fixture.get("states")
        if not isinstance(rows, list) or not rows:
            raise ModelError("INVALID_STATE")
        self.states = {}
        for row in rows:
            state = read_state(row)
            if state.id in self.states:
                raise ModelError("DUPLICATE_ID")
            self.states[state.id] = state
        self.current = fixture.get("initial", rows[0]["id"])
        if self.current not in self.states:
            raise ModelError("INVALID_INITIAL")
        self.events = fixture.get("events", [])
        if not isinstance(self.events, list):
            raise ModelError("INVALID_FIXTURE")
        self.trace = []
        self.steps = []

    def log(self, actions):
        for action in actions:
            if isinstance(action, str):
                self.trace.append(action)

    def receive(self, event):
        state = self.states[self.current]
        for transition in state.transitions:
            if transition.get("event") != event:
                continue
            target = transition.get("target")
            if target is None:
                self.log(transition.get("actions", []))
                break
            if target not in self.states:
                raise ModelError("UNKNOWN_TARGET")
            self.log(state.exit)
            self.log(transition.get("actions", []))
            self.current = target
            self.log(self.states[target].entry)
            break

    def snapshot(self, event):
        self.steps.append({"event": event, "active": [self.current]})

    def replay(self):
        self.log(self.states[self.current].entry)
        self.snapshot(None)
        for event in self.events:
            self.receive(event)
            self.snapshot(event)
        return {
            "steps": self.steps,
            "trace": self.trace,
            "error": None,
        }


def replay(fixture):
    try:
        return Workflow(fixture).replay()
    except ModelError as exc:
        code = str(exc)
    except (KeyError, TypeError, AttributeError):
        code = "INVALID_FIXTURE"
    return {
        "steps": [],
        "trace": [],
        "error": code,
    }
