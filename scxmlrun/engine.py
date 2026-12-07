"""Replay SCXML 1.0 statecharts and report each stable macrostep.

Implements the control semantics of W3C SCXML 1.0 (chapter 3 and the
Appendix D algorithm): compound, parallel, final and history states,
internal and external transitions, event descriptors, an internal event
queue for raised and completion (done.state.*) events, eventless
transitions and conflict resolution between candidate transitions.
"""
from collections import deque

MAX_MICROSTEPS = 10000

ATOMIC = "atomic"
COMPOUND = "compound"
PARALLEL = "parallel"
FINAL = "final"
SHALLOW = "shallow"
DEEP = "deep"
ROOT = "root"

STATE_KINDS = (ATOMIC, COMPOUND, PARALLEL, FINAL, SHALLOW, DEEP)
HISTORY_KINDS = (SHALLOW, DEEP)
LEAF_KINDS = (ATOMIC, FINAL)
COMPOUND_KINDS = (COMPOUND, ROOT)


class ModelError(ValueError):
    pass


# ---------------------------------------------------------------- model

class State:
    def __init__(self, sid, kind, parent, order):
        self.id = sid
        self.kind = kind
        self.parent = parent
        self.order = order
        self.children = []
        self.transitions = []
        self.onentry = []
        self.onexit = []
        self.initial_ids = []
        self.initial = []
        self.initial_actions = []
        self.default_ids = []
        self.default_targets = []
        self.default_actions = []


class Transition:
    def __init__(self, source, index):
        self.source = source
        self.index = index
        self.descriptors = None
        self.cond_id = None
        self.cond = None
        self.target_ids = []
        self.targets = []
        self.internal = False
        self.actions = []
        self.domain = None


def read_actions(value, code):
    if value is None:
        return []
    if not isinstance(value, list):
        raise ModelError(code)
    for action in value:
        if isinstance(action, str):
            continue
        if isinstance(action, dict) and list(action) == ["raise"] \
                and isinstance(action["raise"], str):
            continue
        raise ModelError(code)
    return list(value)


def read_id_list(value, code):
    if isinstance(value, str):
        return [value]
    if isinstance(value, list) and all(isinstance(v, str) for v in value):
        return list(value)
    raise ModelError(code)


def is_descendant(state, ancestor):
    node = state.parent
    while node is not None:
        if node is ancestor:
            return True
        node = node.parent
    return False


def is_descendant_or_self(state, ancestor):
    return state is ancestor or is_descendant(state, ancestor)


def proper_ancestors(state, stop=None):
    out = []
    node = state.parent
    while node is not None and node is not stop:
        out.append(node)
        node = node.parent
    return out


def nearest_common_ancestor(a, b):
    seen = {a}
    node = a.parent
    while node is not None:
        seen.add(node)
        node = node.parent
    node = b
    while node is not None:
        if node in seen:
            return node
        node = node.parent
    return None


def check_legal_target_set(states, code):
    for i, first in enumerate(states):
        for second in states[i + 1:]:
            if is_descendant_or_self(first, second) \
                    or is_descendant_or_self(second, first):
                raise ModelError(code)
            common = nearest_common_ancestor(first, second)
            if common is None or common.kind != PARALLEL:
                raise ModelError(code)


def name_match(descriptor, event):
    return descriptor == "*" or descriptor == event \
        or event.startswith(descriptor + ".")


class Model:
    def __init__(self, fixture):
        if not isinstance(fixture, dict):
            raise ModelError("INVALID_FIXTURE")
        rows = fixture.get("states")
        if not isinstance(rows, list) or not rows:
            raise ModelError("INVALID_STATE")
        self.ids = {}
        self.counter = 0
        self.root = State("", ROOT, None, self.counter)
        self.counter += 1
        for row in rows:
            self.root.children.append(self.build_state(row, self.root))
        events = fixture.get("events", [])
        if not isinstance(events, list) \
                or not all(isinstance(e, str) for e in events):
            raise ModelError("INVALID_FIXTURE")
        self.events = events
        initial = fixture.get("initial")
        if initial is None:
            self.root.initial_ids = [self.root.children[0].id]
        else:
            self.root.initial_ids = read_id_list(initial, "INVALID_INITIAL")
        self.resolve()

    def build_state(self, row, parent):
        if not isinstance(row, dict) or not isinstance(row.get("id"), str):
            raise ModelError("INVALID_STATE")
        sid = row["id"]
        if sid in self.ids:
            raise ModelError("DUPLICATE_ID")
        children_rows = row.get("states")
        kind = row.get("type")
        if kind is None:
            kind = COMPOUND if children_rows else ATOMIC
        if kind not in STATE_KINDS:
            raise ModelError("INVALID_STATE")
        if kind in (COMPOUND, PARALLEL):
            if not isinstance(children_rows, list) or not children_rows:
                raise ModelError("INVALID_STATE")
        elif children_rows:
            raise ModelError("INVALID_STATE")
        state = State(sid, kind, parent, self.counter)
        self.counter += 1
        self.ids[sid] = state
        state.onentry = read_actions(row.get("onEntry"), "INVALID_STATE")
        state.onexit = read_actions(row.get("onExit"), "INVALID_STATE")
        transitions = row.get("transitions", [])
        if not isinstance(transitions, list):
            raise ModelError("INVALID_STATE")
        if kind in (FINAL,) + HISTORY_KINDS and transitions:
            raise ModelError("INVALID_STATE")
        if kind in HISTORY_KINDS:
            default = row.get("default")
            if not isinstance(default, dict):
                raise ModelError("INVALID_HISTORY")
            state.default_ids = read_id_list(default.get("target"),
                                             "INVALID_HISTORY")
            if not state.default_ids:
                raise ModelError("INVALID_HISTORY")
            state.default_actions = read_actions(default.get("actions"),
                                                 "INVALID_HISTORY")
        if kind == COMPOUND:
            if row.get("initial") is not None:
                state.initial_ids = read_id_list(row.get("initial"),
                                                 "INVALID_INITIAL")
            state.initial_actions = read_actions(row.get("initial_actions"),
                                                 "INVALID_STATE")
        for trow in transitions:
            state.transitions.append(
                self.build_transition(trow, state, len(state.transitions)))
        for crow in children_rows or []:
            state.children.append(self.build_state(crow, state))
        return state

    def build_transition(self, row, source, index):
        if not isinstance(row, dict):
            raise ModelError("INVALID_TRANSITION")
        transition = Transition(source, index)
        event = row.get("event")
        if event is None:
            transition.descriptors = None
        elif isinstance(event, str):
            transition.descriptors = event.split() or None
        else:
            raise ModelError("INVALID_TRANSITION")
        cond = row.get("in")
        if cond is not None and not isinstance(cond, str):
            raise ModelError("INVALID_TRANSITION")
        transition.cond_id = cond
        ttype = row.get("type", "external")
        if ttype not in ("external", "internal"):
            raise ModelError("INVALID_TRANSITION")
        transition.internal = ttype == "internal"
        if row.get("target") is not None:
            transition.target_ids = read_id_list(row.get("target"),
                                                 "INVALID_TRANSITION")
        transition.actions = read_actions(row.get("actions"),
                                          "INVALID_TRANSITION")
        return transition

    def resolve_ids(self, ids, code):
        out = []
        for sid in ids:
            state = self.ids.get(sid)
            if state is None:
                raise ModelError(code)
            out.append(state)
        return out

    def resolve_initial(self, state, ids):
        if not ids:
            raise ModelError("INVALID_INITIAL")
        targets = self.resolve_ids(ids, "INVALID_INITIAL")
        for target in targets:
            if target.parent is not state:
                raise ModelError("INVALID_INITIAL")
        check_legal_target_set(targets, "INVALID_INITIAL")
        return targets

    def resolve(self):
        self.root.initial = self.resolve_initial(self.root,
                                                 self.root.initial_ids)
        for state in list(self.ids.values()):
            if state.kind == COMPOUND:
                if state.initial_ids:
                    state.initial = self.resolve_initial(state,
                                                         state.initial_ids)
                else:
                    first = next((c for c in state.children
                                  if c.kind not in HISTORY_KINDS), None)
                    if first is None:
                        raise ModelError("INVALID_INITIAL")
                    state.initial = [first]
            if state.kind in HISTORY_KINDS:
                state.default_targets = self.resolve_ids(state.default_ids,
                                                         "INVALID_HISTORY")
                for target in state.default_targets:
                    if not is_descendant(target, state.parent):
                        raise ModelError("INVALID_HISTORY")
                check_legal_target_set(state.default_targets,
                                       "INVALID_HISTORY")
            for transition in state.transitions:
                transition.targets = self.resolve_ids(transition.target_ids,
                                                      "UNKNOWN_TARGET")
                check_legal_target_set(transition.targets,
                                       "INVALID_TARGET_SET")
                if transition.cond_id is not None:
                    cond = self.ids.get(transition.cond_id)
                    if cond is None:
                        raise ModelError("INVALID_TRANSITION")
                    transition.cond = cond
                if transition.targets:
                    transition.domain = self.transition_domain(transition)

    @staticmethod
    def transition_domain(transition):
        source = transition.source
        targets = transition.targets
        if transition.internal and source.kind == COMPOUND \
                and all(is_descendant(t, source) for t in targets):
            return source
        node = source.parent
        while node is not None:
            if node.kind in COMPOUND_KINDS \
                    and all(is_descendant(t, node) for t in targets):
                return node
            node = node.parent
        return source


# ---------------------------------------------------------------- runtime

class Workflow:
    def __init__(self, fixture):
        model = Model(fixture)
        self.root = model.root
        self.events = model.events
        self.configuration = {self.root}
        self.history = {}
        self.internal_queue = deque()
        self.trace = []
        self.steps = []
        self.running = True

    # -- helpers

    def exec_actions(self, actions):
        for action in actions:
            if isinstance(action, str):
                self.trace.append(action)
            else:
                self.internal_queue.append(action["raise"])

    def in_final(self, state):
        if state.kind == COMPOUND:
            return any(c.kind == FINAL and c in self.configuration
                       for c in state.children)
        if state.kind == PARALLEL:
            return all(self.in_final(c) for c in state.children
                       if c.kind not in HISTORY_KINDS)
        return False

    # -- transition selection

    def select(self, event):
        enabled = []
        atoms = sorted((s for s in self.configuration
                        if s.kind in LEAF_KINDS),
                       key=lambda s: s.order)
        for atom in atoms:
            hit = None
            for state in [atom] + proper_ancestors(atom):
                for t in state.transitions:
                    if event is None:
                        match = t.descriptors is None
                    else:
                        match = t.descriptors is not None and any(
                            name_match(d, event) for d in t.descriptors)
                    if match and (t.cond is None
                                  or t.cond in self.configuration):
                        hit = t
                        break
                if hit is not None:
                    break
            if hit is not None and hit not in enabled:
                enabled.append(hit)
        return self.filter_preempted(enabled)

    def filter_preempted(self, enabled):
        filtered = []
        for t1 in enabled:
            exit1 = self.compute_exit_set([t1])
            preempted = False
            for t2 in list(filtered):
                if exit1 & self.compute_exit_set([t2]):
                    if is_descendant(t1.source, t2.source):
                        filtered.remove(t2)
                    else:
                        preempted = True
            if not preempted:
                filtered.append(t1)
        filtered.sort(key=lambda t: (t.source.order, t.index))
        return filtered

    # -- exit / entry sets

    def compute_exit_set(self, transitions):
        exits = set()
        for t in transitions:
            if t.domain is None:
                continue
            for s in self.configuration:
                if s is not self.root and is_descendant(s, t.domain):
                    exits.add(s)
        return exits

    def effective_targets(self, transition):
        out = []
        for target in transition.targets:
            if target.kind in HISTORY_KINDS:
                recorded = self.history.get(target.id)
                out.extend(recorded if recorded else target.default_targets)
            else:
                out.append(target)
        return out

    def compute_entry_set(self, transitions):
        states_to_enter = set()
        default_entry = set()
        default_history = {}

        def add_descendants(state):
            if state.kind in HISTORY_KINDS:
                recorded = self.history.get(state.id)
                if recorded:
                    targets = recorded
                else:
                    targets = state.default_targets
                    default_history[state.parent.id] = state.default_actions
                for t in targets:
                    add_descendants(t)
                for t in targets:
                    add_ancestors(t, state.parent)
                return
            states_to_enter.add(state)
            if state.kind == COMPOUND:
                default_entry.add(state)
                for t in state.initial:
                    add_descendants(t)
                for t in state.initial:
                    add_ancestors(t, state)
            elif state.kind == PARALLEL:
                for child in state.children:
                    if child.kind not in HISTORY_KINDS:
                        add_descendants(child)

        def add_ancestors(state, ancestor):
            for anc in proper_ancestors(state, ancestor):
                if anc is self.root:
                    continue
                states_to_enter.add(anc)
                if anc.kind == PARALLEL:
                    for child in anc.children:
                        if child.kind in HISTORY_KINDS:
                            continue
                        if not any(is_descendant_or_self(s, child)
                                   for s in states_to_enter):
                            add_descendants(child)

        for t in transitions:
            for target in t.targets:
                add_descendants(target)
        for t in transitions:
            if t.targets:
                for s in self.effective_targets(t):
                    add_ancestors(s, t.domain)
        return states_to_enter, default_entry, default_history

    # -- microstep

    def exit_states(self, transitions):
        exit_set = self.compute_exit_set(transitions)
        for s in sorted(exit_set, key=lambda s: s.order):
            for h in s.children:
                if h.kind == DEEP:
                    self.history[h.id] = sorted(
                        (x for x in self.configuration
                         if x.kind in LEAF_KINDS and is_descendant(x, s)),
                        key=lambda x: x.order)
                elif h.kind == SHALLOW:
                    self.history[h.id] = sorted(
                        (x for x in self.configuration if x.parent is s),
                        key=lambda x: x.order)
        for s in sorted(exit_set, key=lambda s: s.order, reverse=True):
            self.exec_actions(s.onexit)
            self.configuration.discard(s)

    def enter_states(self, transitions):
        states_to_enter, default_entry, default_history = \
            self.compute_entry_set(transitions)
        for s in sorted(states_to_enter, key=lambda s: s.order):
            self.configuration.add(s)
            self.exec_actions(s.onentry)
            if s in default_entry:
                self.exec_actions(s.initial_actions)
            if s.id in default_history:
                self.exec_actions(default_history[s.id])
            if s.kind == FINAL:
                parent = s.parent
                if parent is self.root:
                    self.running = False
                else:
                    self.internal_queue.append("done.state." + parent.id)
                    grand = parent.parent
                    if grand is not None and grand.kind == PARALLEL and all(
                            self.in_final(c) for c in grand.children
                            if c.kind not in HISTORY_KINDS):
                        self.internal_queue.append("done.state." + grand.id)

    def microstep(self, transitions):
        self.exit_states(transitions)
        for t in transitions:
            self.exec_actions(t.actions)
        self.enter_states(transitions)

    def stabilize(self):
        seen = set()
        count = 0
        while self.running:
            enabled = self.select(None)
            if not enabled:
                if not self.internal_queue:
                    return
                event = self.internal_queue.popleft()
                enabled = self.select(event)
                if not enabled:
                    continue
            self.microstep(enabled)
            count += 1
            if count > MAX_MICROSTEPS:
                raise ModelError("MICROSTEP_LIMIT")
            key = (frozenset(s.id for s in self.configuration),
                   tuple(self.internal_queue))
            if key in seen:
                raise ModelError("MICROSTEP_LOOP")
            seen.add(key)

    # -- macrostep driver

    def snapshot(self, event):
        active = [s.id for s in sorted(self.configuration,
                                       key=lambda s: s.order)
                  if s.kind in LEAF_KINDS]
        self.steps.append({"event": event, "active": active})

    def replay(self):
        initial = Transition(self.root, 0)
        initial.targets = self.root.initial
        initial.domain = self.root
        self.enter_states([initial])
        self.stabilize()
        self.snapshot(None)
        for event in self.events:
            if not self.running:
                break
            enabled = self.select(event)
            if enabled:
                self.microstep(enabled)
            self.stabilize()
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
