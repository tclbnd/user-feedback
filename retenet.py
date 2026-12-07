"""Incremental Forgy Rete replay for cart/order/membership rules.

The public entry point remains :func:`evaluate`.  Rules are compiled into
shared alpha memories and a remembered beta join/absence network.  Added,
retracted and modified fact versions are propagated incrementally.
"""

from __future__ import annotations

import argparse
import json
import math
import sys
from dataclasses import dataclass
from functools import cmp_to_key
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

ROOT = "root"
VARIABLE_PREFIX = "$"
DEFAULT_LIMIT = 1000


class ReplayError(Exception):
    """An expected replay/validation error with a stable machine code."""

    def __init__(self, code: str):
        super().__init__(code)
        self.code = code


def error(code: str) -> Dict[str, Dict[str, str]]:
    return {"error": {"code": code}}


def is_json_scalar(value: Any) -> bool:
    if value is None or isinstance(value, (str, bool, int)):
        return True
    if isinstance(value, float):
        return math.isfinite(value)
    return False


def is_variable(value: Any) -> bool:
    return isinstance(value, str) and value.startswith(VARIABLE_PREFIX)


def json_equal(left: Any, right: Any) -> bool:
    """JSON equality with bool kept distinct from numeric values."""
    if isinstance(left, bool) or isinstance(right, bool):
        return isinstance(left, bool) and isinstance(right, bool) and left == right
    if isinstance(left, (int, float)) and isinstance(right, (int, float)):
        return left == right
    return left == right


def scalar_key(value: Any) -> Tuple[str, Any]:
    """Hashable representation keeping JSON bool/number/string apart."""
    if isinstance(value, bool):
        return ("bool", value)
    if isinstance(value, int):
        return ("int", value)
    if isinstance(value, float):
        return ("float", value)
    if value is None:
        return ("null", None)
    return (type(value).__name__, value)


def id_sort_key(value: Any) -> Tuple[int, Any]:
    if isinstance(value, str):
        return (0, value)
    if isinstance(value, bool):
        return (1, str(value))
    if isinstance(value, (int, float)):
        return (2, float(value))
    if value is None:
        return (3, "")
    return (4, str(value))


def match(pattern: Dict[str, Any], fact: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """Single-condition compatibility helper used by callers/tests."""
    if not isinstance(pattern, dict) or not isinstance(fact, dict):
        return None
    if fact.get("kind") != pattern.get("kind"):
        return None
    fields = dict(fact.get("attrs") or {})
    fields["@id"] = fact.get("id")

    bindings: Dict[str, Any] = {}
    for field, value in (pattern.get("where") or {}).items():
        if field not in fields:
            return None
        if is_variable(value):
            bindings[value] = fields[field]
        elif not json_equal(fields[field], value):
            return None
    return bindings


@dataclass(frozen=True)
class Condition:
    kind: str
    where: Tuple[Tuple[str, Any], ...]
    negated: bool
    constants: Tuple[Tuple[str, Any], ...]
    bindings: Tuple[Tuple[str, str], ...]


@dataclass(frozen=True)
class Action:
    op: str
    fact_id: Any
    attrs: Tuple[Tuple[str, Any], ...]
    kind: Optional[str] = None


@dataclass(frozen=True)
class Rule:
    id: str
    salience: float
    specificity: int
    conditions: Tuple[Condition, ...]
    actions: Tuple[Action, ...]


@dataclass
class Fact:
    id: Any
    kind: str
    attrs: Dict[str, Any]
    recency: int


class Token:
    """A beta-network tuple of positive fact versions and bindings."""

    __slots__ = ("key", "bindings", "facts", "recencies")

    def __init__(
        self,
        key: Tuple[Tuple[Any, int], ...],
        bindings: Dict[str, Any],
        facts: Tuple[Fact, ...],
    ):
        self.key = key
        self.bindings = bindings
        self.facts = facts
        self.recencies = tuple(fact.recency for fact in facts)


class Activation:
    __slots__ = (
        "key",
        "rule",
        "token",
        "seq",
        "ordered_recencies",
        "descending_dedup_recencies",
    )

    def __init__(
        self,
        key: Tuple[str, Tuple[Tuple[Any, int], ...]],
        rule: Rule,
        token: Token,
        seq: int,
    ):
        self.key = key
        self.rule = rule
        self.token = token
        self.seq = seq
        self.ordered_recencies = token.recencies
        self.descending_dedup_recencies = tuple(
            sorted(set(token.recencies), reverse=True)
        )


class AlphaNode:
    """Shared alpha memory for one equivalent literal/field filter."""

    def __init__(self, key: Tuple[Any, ...], condition: Condition,
                 engine: "ReteEngine"):
        self.key = key
        self.engine = engine
        self.kind = condition.kind
        self.tests = condition.where
        self.memory: Dict[Any, Fact] = {}
        self.children: List[Any] = []

    def matches(self, fact: Fact) -> bool:
        # The kind is itself a literal alpha discrimination test.
        self.engine.alpha_checks += 1
        if fact.kind != self.kind:
            return False

        for field, expected in self.tests:
            if field == "@id":
                actual: Any = fact.id
            elif field in fact.attrs:
                actual = fact.attrs[field]
            else:
                return False

            if is_variable(expected):
                # Variable positions require field existence; unification and
                # cross-condition equality happen in beta joins.
                continue

            self.engine.alpha_checks += 1
            if not json_equal(actual, expected):
                return False
        return True

    def add(self, fact: Fact) -> None:
        self.memory[fact.id] = fact
        for child in tuple(self.children):
            child.on_alpha_add(self, fact)

    def remove(self, fact: Fact) -> None:
        self.memory.pop(fact.id, None)
        for child in tuple(self.children):
            child.on_alpha_remove(self, fact)


class RootNode:
    """The single empty beta token.  It is deliberately not counted."""

    def __init__(self):
        self.key = (ROOT,)
        root_token = Token((), {}, ())
        self.memory: Dict[Tuple[Tuple[Any, int], ...], Token] = {
            (): root_token
        }
        self.children: List[Any] = []


class BetaNode:
    """A remembered join or negative-absence node in the beta network."""

    def __init__(
        self,
        node_id: int,
        engine: "ReteEngine",
        parent: Any,
        alpha: AlphaNode,
        condition: Condition,
        negated: bool,
    ):
        self.node_id = node_id
        self.engine = engine
        self.parent = parent
        self.alpha = alpha
        self.condition = condition
        self.negated = negated
        self.key: Tuple[Any, ...] = ()
        self.memory: Dict[Tuple[Tuple[Any, int], ...], Token] = {}
        self.children: List[Any] = []

        self.parent_index: Dict[Tuple[Tuple[Any, int], ...], set] = {}
        self.fact_index: Dict[Any, set] = {}
        self.negative_matches: Dict[Tuple[Tuple[Any, int], ...], set] = {}

    def on_beta_add(self, token: Token) -> None:
        self.on_parent_add(token)

    def on_beta_remove(self, token_key: Tuple[Tuple[Any, int], ...]) -> None:
        self.on_parent_remove(token_key)

    def _add_output(
        self,
        token: Token,
        parent_key: Optional[Tuple[Tuple[Any, int], ...]] = None,
        alpha_fact_id: Any = None,
    ) -> None:
        if token.key in self.memory:
            return
        self.memory[token.key] = token

        if parent_key is not None:
            self.parent_index.setdefault(parent_key, set()).add(token.key)
        if alpha_fact_id is not None:
            self.fact_index.setdefault(alpha_fact_id, set()).add(token.key)

        for child in tuple(self.children):
            child.on_beta_add(token)

    def _remove_output(self, token_key: Tuple[Tuple[Any, int], ...]) -> None:
        if token_key not in self.memory:
            return
        del self.memory[token_key]

        for keys in self.parent_index.values():
            keys.discard(token_key)
        self.parent_index = {
            key: values for key, values in self.parent_index.items() if values
        }
        for keys in self.fact_index.values():
            keys.discard(token_key)
        self.fact_index = {
            key: values for key, values in self.fact_index.items() if values
        }

        for child in tuple(self.children):
            child.on_beta_remove(token_key)

    def _bind(self, fact: Fact, bindings: Dict[str, Any]) -> bool:
        for field, variable in self.condition.bindings:
            if field == "@id":
                actual = fact.id
            elif field in fact.attrs:
                actual = fact.attrs[field]
            else:
                return False

            if variable in bindings:
                if not json_equal(bindings[variable], actual):
                    return False
            else:
                bindings[variable] = actual
        return True

    def _positive_token(self, parent: Token, fact: Fact,
                        bindings: Dict[str, Any]) -> Token:
        return Token(
            parent.key + ((fact.id, fact.recency),),
            bindings,
            parent.facts + (fact,),
        )

    def on_parent_add(self, parent_token: Token) -> None:
        if self.negated:
            matching_ids = set()
            for fact in self.alpha.memory.values():
                probe = dict(parent_token.bindings)
                if self._bind(fact, probe):
                    matching_ids.add(fact.id)
            self.negative_matches[parent_token.key] = matching_ids
            if not matching_ids:
                self._add_output(parent_token, parent_key=parent_token.key)
            return

        for fact in self.alpha.memory.values():
            bindings = dict(parent_token.bindings)
            if self._bind(fact, bindings):
                token = self._positive_token(parent_token, fact, bindings)
                self._add_output(
                    token,
                    parent_key=parent_token.key,
                    alpha_fact_id=fact.id,
                )

    def on_parent_remove(self, parent_key: Tuple[Tuple[Any, int], ...]) -> None:
        if self.negated:
            self.negative_matches.pop(parent_key, None)
            self._remove_output(parent_key)
            return

        output_keys = list(self.parent_index.get(parent_key, ()))
        for output_key in output_keys:
            self._remove_output(output_key)
        self.parent_index.pop(parent_key, None)

    def on_alpha_add(self, _alpha: AlphaNode, fact: Fact) -> None:
        for parent_token in list(self.parent.memory.values()):
            if self.negated:
                probe = dict(parent_token.bindings)
                if not self._bind(fact, probe):
                    continue
                matches = self.negative_matches.setdefault(
                    parent_token.key, set()
                )
                if fact.id in matches:
                    continue
                was_absent = not matches
                matches.add(fact.id)
                if was_absent:
                    self._remove_output(parent_token.key)
                continue

            bindings = dict(parent_token.bindings)
            if self._bind(fact, bindings):
                token = self._positive_token(parent_token, fact, bindings)
                self._add_output(
                    token,
                    parent_key=parent_token.key,
                    alpha_fact_id=fact.id,
                )

    def on_alpha_remove(self, _alpha: AlphaNode, fact: Fact) -> None:
        if self.negated:
            for parent_key, matches in list(self.negative_matches.items()):
                if fact.id not in matches:
                    continue
                matches.remove(fact.id)
                if matches:
                    continue
                parent_token = self.parent.memory.get(parent_key)
                if parent_token is not None and parent_key not in self.memory:
                    self._add_output(parent_token, parent_key=parent_key)
            return

        for output_key in list(self.fact_index.get(fact.id, ())):
            self._remove_output(output_key)


class ProductionNode:
    """Terminal rule node: complete tokens become agenda activations."""

    def __init__(self, rule: Rule, engine: "ReteEngine"):
        self.rule = rule
        self.engine = engine

    def on_beta_add(self, token: Token) -> None:
        self.engine.enqueue(self.rule, token)

    def on_beta_remove(self, token_key: Tuple[Tuple[Any, int], ...]) -> None:
        self.engine.cancel(self.rule.id, token_key)


class ReteEngine:
    def __init__(self, rules: List[Rule]):
        self.rules = rules
        self.working_memory: Dict[Any, Fact] = {}
        self.clock = 0
        self.fired: List[Dict[str, Any]] = []
        self.fired_keys: set = set()
        self.agenda: Dict[
            Tuple[str, Tuple[Tuple[Any, int], ...]], Activation
        ] = {}
        self.activation_seq = 0

        self.root = RootNode()
        self.alpha_nodes: List[AlphaNode] = []
        self.alpha_by_key: Dict[Tuple[Any, ...], AlphaNode] = {}
        self.beta_nodes: List[BetaNode] = []
        self.beta_by_key: Dict[Tuple[Any, ...], BetaNode] = {}
        self.productions: List[ProductionNode] = []
        self.alpha_checks = 0

        self._compile()

    @staticmethod
    def _alpha_key(condition: Condition) -> Tuple[Any, ...]:
        return (
            condition.kind,
            tuple(
                (field, scalar_key(value))
                for field, value in condition.constants
            ),
            tuple(sorted(field for field, _variable in condition.bindings)),
        )

    def _get_alpha(self, condition: Condition) -> AlphaNode:
        key = self._alpha_key(condition)
        node = self.alpha_by_key.get(key)
        if node is None:
            node = AlphaNode(key, condition, self)
            self.alpha_by_key[key] = node
            self.alpha_nodes.append(node)
        return node

    def _compile(self) -> None:
        for rule in self.rules:
            parent: Any = self.root
            for condition in rule.conditions:
                alpha = self._get_alpha(condition)
                node_key = (
                    parent.key,
                    alpha.key,
                    condition.negated,
                    tuple(condition.bindings),
                )
                node = self.beta_by_key.get(node_key)
                if node is None:
                    node = BetaNode(
                        len(self.beta_nodes),
                        self,
                        parent,
                        alpha,
                        condition,
                        condition.negated,
                    )
                    node.key = node_key
                    self.beta_by_key[node_key] = node
                    self.beta_nodes.append(node)
                    parent.children.append(node)
                    alpha.children.append(node)

                    # Compilation happens before facts are inserted.  The root
                    # already has its empty token; replay it into a new first
                    # beta node so an all-absence chain has its initial memory.
                    for existing_token in list(parent.memory.values()):
                        node.on_beta_add(existing_token)
                parent = node

            production = ProductionNode(rule, self)
            parent.children.append(production)
            # A shared terminal node may already hold compile-time absence tokens.
            for existing_token in list(parent.memory.values()):
                production.on_beta_add(existing_token)
            self.productions.append(production)

    def enqueue(self, rule: Rule, token: Token) -> None:
        activation_key = (rule.id, token.key)
        # Same rule plus same positive fact versions is one business event.
        if activation_key in self.fired_keys or activation_key in self.agenda:
            return
        activation = Activation(
            activation_key, rule, token, self.activation_seq
        )
        self.activation_seq += 1
        self.agenda[activation_key] = activation

    def cancel(self, rule_id: str, token_key: Tuple[Tuple[Any, int], ...]) -> None:
        self.agenda.pop((rule_id, token_key), None)

    @staticmethod
    def _compare_descending_vectors(left: Tuple[int, ...],
                                    right: Tuple[int, ...]) -> int:
        for left_value, right_value in zip(left, right):
            if left_value != right_value:
                return -1 if left_value > right_value else 1
        # A shared prefix is ordered with the longer vector first.
        if len(left) != len(right):
            return -1 if len(left) > len(right) else 1
        return 0

    @staticmethod
    def _compare_ascending_vectors(left: Tuple[int, ...],
                                   right: Tuple[int, ...]) -> int:
        for left_value, right_value in zip(left, right):
            if left_value != right_value:
                return -1 if left_value < right_value else 1
        if len(left) != len(right):
            return -1 if len(left) < len(right) else 1
        return 0

    def _compare_activations(self, left: Activation, right: Activation) -> int:
        left_rule = left.rule
        right_rule = right.rule

        if left_rule.salience != right_rule.salience:
            return -1 if left_rule.salience > right_rule.salience else 1

        vector_order = self._compare_descending_vectors(
            left.descending_dedup_recencies,
            right.descending_dedup_recencies,
        )
        if vector_order:
            return vector_order

        if left_rule.specificity != right_rule.specificity:
            return -1 if left_rule.specificity > right_rule.specificity else 1

        if left_rule.id != right_rule.id:
            return -1 if left_rule.id < right_rule.id else 1

        ordered_order = self._compare_ascending_vectors(
            left.ordered_recencies,
            right.ordered_recencies,
        )
        if ordered_order:
            return ordered_order

        return left.seq - right.seq

    def _next_activation(self) -> Optional[Activation]:
        if not self.agenda:
            return None
        activation = min(
            self.agenda.values(),
            key=cmp_to_key(self._compare_activations),
        )
        del self.agenda[activation.key]
        return activation

    def _new_version(self, fact_id: Any, kind: str,
                     attrs: Dict[str, Any]) -> Fact:
        self.clock += 1
        return Fact(fact_id, kind, dict(attrs), self.clock)

    def insert_fact(self, fact: Fact) -> None:
        self.working_memory[fact.id] = fact
        for alpha in self.alpha_nodes:
            if alpha.matches(fact):
                alpha.add(fact)

    def retract_network_fact(self, fact: Fact) -> None:
        for alpha in self.alpha_nodes:
            if fact.id in alpha.memory:
                alpha.remove(fact)

    def assert_fact(self, fact_id: Any, kind: str,
                    attrs: Optional[Dict[str, Any]] = None) -> Fact:
        if fact_id in self.working_memory:
            raise ReplayError("DUPLICATE_FACT")
        fact = self._new_version(fact_id, kind, attrs or {})
        self.insert_fact(fact)
        return fact

    def modify_fact(self, fact_id: Any,
                    attrs: Optional[Dict[str, Any]] = None) -> Fact:
        old = self.working_memory.get(fact_id)
        if old is None:
            raise ReplayError("UNKNOWN_FACT")
        merged = {**old.attrs, **(attrs or {})}
        new = self._new_version(fact_id, old.kind, merged)

        # Incremental update as old-version retraction + new-version assert.
        self.retract_network_fact(old)
        self.working_memory[fact_id] = new
        for alpha in self.alpha_nodes:
            if alpha.matches(new):
                alpha.add(new)
        return new

    def retract_fact(self, fact_id: Any) -> None:
        old = self.working_memory.get(fact_id)
        if old is None:
            raise ReplayError("UNKNOWN_FACT")
        del self.working_memory[fact_id]
        self.retract_network_fact(old)

    @staticmethod
    def _substitute(value: Any, bindings: Dict[str, Any]) -> Any:
        if is_variable(value):
            return bindings.get(value, value)
        return value

    def execute_action(self, action: Action,
                        bindings: Dict[str, Any]) -> None:
        fact_id = self._substitute(action.fact_id, bindings)
        attrs = {
            key: self._substitute(value, bindings)
            for key, value in action.attrs
        }

        if action.op == "assert":
            if fact_id in self.working_memory:
                raise ReplayError("DUPLICATE_FACT")
            fact = self._new_version(fact_id, action.kind or "fact", attrs)
            self.insert_fact(fact)
        elif action.op == "modify":
            old = self.working_memory.get(fact_id)
            if old is None:
                raise ReplayError("UNKNOWN_FACT")
            merged = {**old.attrs, **attrs}
            new = self._new_version(fact_id, old.kind, merged)
            self.retract_network_fact(old)
            self.working_memory[fact_id] = new
            for alpha in self.alpha_nodes:
                if alpha.matches(new):
                    alpha.add(new)
        elif action.op == "retract":
            old = self.working_memory.get(fact_id)
            if old is None:
                raise ReplayError("UNKNOWN_FACT")
            del self.working_memory[fact_id]
            self.retract_network_fact(old)
        else:  # pragma: no cover - compilation validates this
            raise ReplayError("BAD_RULE")

    def run(self, limit: int = DEFAULT_LIMIT) -> None:
        if isinstance(limit, bool) or not isinstance(limit, int) or limit < 0:
            raise ReplayError("BAD_OPERATION")

        steps = 0
        while steps < limit:
            activation = self._next_activation()
            if activation is None:
                return

            self.fired_keys.add(activation.key)
            token = activation.token
            self.fired.append({
                "rule": activation.rule.id,
                "facts": [fact.id for fact in token.facts],
                "recency": list(token.recencies),
            })

            for action in activation.rule.actions:
                self.execute_action(action, token.bindings)
            steps += 1

        if self.agenda:
            raise ReplayError("STEP_LIMIT")

    def stats(self) -> Dict[str, int]:
        return {
            "alpha_nodes": len(self.alpha_nodes),
            "alpha_items": sum(len(node.memory) for node in self.alpha_nodes),
            "alpha_checks": self.alpha_checks,
            "beta_nodes": len(self.beta_nodes),
            "beta_tokens": sum(len(node.memory) for node in self.beta_nodes),
        }

    def result(self, error_code: Optional[str] = None) -> Dict[str, Any]:
        facts = [
            {
                "id": fact.id,
                "kind": fact.kind,
                "attrs": fact.attrs,
                "recency": fact.recency,
            }
            for fact in sorted(
                self.working_memory.values(),
                key=lambda item: id_sort_key(item.id),
            )
        ]
        result: Dict[str, Any] = {
            "fired": self.fired,
            "facts": facts,
            "stats": self.stats(),
        }
        if error_code is not None:
            result["error"] = {"code": error_code}
        return result


def _require_object(value: Any, code: str) -> Dict[str, Any]:
    if not isinstance(value, dict):
        raise ReplayError(code)
    return value


def _validate_where(where: Any) -> Tuple[Tuple[str, Any], ...]:
    if where is None:
        return ()
    if not isinstance(where, dict):
        raise ReplayError("BAD_RULE")
    items: List[Tuple[str, Any]] = []
    for field, value in where.items():
        if not isinstance(field, str) or not is_json_scalar(value):
            raise ReplayError("BAD_RULE")
        items.append((field, value))
    return tuple(items)


def compile_rule(raw_rule: Any) -> Rule:
    rule_data = _require_object(raw_rule, "BAD_RULE")

    rule_id = rule_data.get("id")
    if not isinstance(rule_id, str) or not rule_id:
        raise ReplayError("BAD_RULE")

    salience = rule_data.get("salience", 0)
    if isinstance(salience, bool) or not isinstance(salience, (int, float)):
        raise ReplayError("BAD_RULE")
    if isinstance(salience, float) and not math.isfinite(salience):
        raise ReplayError("BAD_RULE")
    salience_value = float(salience)

    raw_when = rule_data.get("when")
    if not isinstance(raw_when, list) or not raw_when:
        raise ReplayError("BAD_RULE")

    conditions: List[Condition] = []
    bound_variables = set()
    specificity = 0

    for raw_condition in raw_when:
        condition_data = _require_object(raw_condition, "BAD_RULE")
        kind = condition_data.get("kind")
        if not isinstance(kind, str) or not kind:
            raise ReplayError("BAD_RULE")

        where = _validate_where(condition_data.get("where"))
        specificity += 1 + len(where)

        negated = condition_data.get("not", False)
        if not isinstance(negated, bool):
            raise ReplayError("BAD_RULE")

        constants: List[Tuple[str, Any]] = []
        bindings: List[Tuple[str, str]] = []
        for field, value in where:
            if is_variable(value):
                bindings.append((field, value))
            else:
                constants.append((field, value))

        if negated:
            for _field, variable in bindings:
                if variable not in bound_variables:
                    raise ReplayError("BAD_RULE")
        else:
            bound_variables.update(variable for _field, variable in bindings)

        conditions.append(
            Condition(
                kind=kind,
                where=where,
                negated=negated,
                constants=tuple(constants),
                bindings=tuple(bindings),
            )
        )

    raw_then = rule_data.get("then", [])
    if raw_then is None:
        raw_then = []
    if not isinstance(raw_then, list):
        raise ReplayError("BAD_RULE")

    actions: List[Action] = []
    for raw_action in raw_then:
        action_data = _require_object(raw_action, "BAD_RULE")
        op = action_data.get("op")
        if op not in ("assert", "modify", "retract"):
            raise ReplayError("BAD_RULE")

        action_id = action_data.get("id")
        if not is_json_scalar(action_id) or action_id is None:
            raise ReplayError("BAD_RULE")

        raw_attrs = action_data.get("attrs", {})
        if raw_attrs is None:
            raw_attrs = {}
        if not isinstance(raw_attrs, dict):
            raise ReplayError("BAD_RULE")
        attrs: List[Tuple[str, Any]] = []
        for key, value in raw_attrs.items():
            if not isinstance(key, str) or not is_json_scalar(value):
                raise ReplayError("BAD_RULE")
            attrs.append((key, value))

        kind = action_data.get("kind")
        if op == "assert":
            if not isinstance(kind, str) or not kind:
                raise ReplayError("BAD_RULE")
        elif kind is not None and not isinstance(kind, str):
            raise ReplayError("BAD_RULE")

        references: List[Any] = [action_id]
        references.extend(value for _key, value in attrs)
        for reference in references:
            if is_variable(reference) and reference not in bound_variables:
                raise ReplayError("BAD_RULE")

        actions.append(
            Action(
                op=op,
                fact_id=action_id,
                attrs=tuple(attrs),
                kind=kind if op == "assert" else None,
            )
        )

    return Rule(
        id=rule_id,
        salience=salience_value,
        specificity=specificity,
        conditions=tuple(conditions),
        actions=tuple(actions),
    )


def validate_operation(op: Any) -> None:
    data = _require_object(op, "BAD_OPERATION")
    verb = data.get("op")
    if verb not in ("assert", "modify", "retract", "run"):
        raise ReplayError("BAD_OPERATION")

    if verb == "run":
        if "limit" in data:
            limit = data["limit"]
            if isinstance(limit, bool) or not isinstance(limit, int):
                raise ReplayError("BAD_OPERATION")
            if limit < 0:
                raise ReplayError("BAD_OPERATION")
        return

    fact_id = data.get("id")
    if not isinstance(fact_id, str) or not fact_id:
        raise ReplayError("BAD_OPERATION")

    if verb == "assert":
        kind = data.get("kind")
        if not isinstance(kind, str) or not kind:
            raise ReplayError("BAD_OPERATION")

    if verb in ("assert", "modify"):
        attrs = data.get("attrs", {})
        if attrs is None:
            attrs = {}
        if not isinstance(attrs, dict):
            raise ReplayError("BAD_OPERATION")
        for key, value in attrs.items():
            if not isinstance(key, str) or not is_json_scalar(value):
                raise ReplayError("BAD_OPERATION")


def evaluate(data: Any) -> Dict[str, Any]:
    if not isinstance(data, dict):
        return error("BAD_FIXTURE")

    raw_rules = data.get("rules")
    raw_ops = data.get("ops")
    if not isinstance(raw_rules, list) or not isinstance(raw_ops, list):
        return error("BAD_FIXTURE")

    try:
        rule_ids = set()
        rules: List[Rule] = []
        for raw_rule in raw_rules:
            rule = compile_rule(raw_rule)
            if rule.id in rule_ids:
                raise ReplayError("BAD_RULE")
            rule_ids.add(rule.id)
            rules.append(rule)
    except ReplayError as exc:
        return error(exc.code)

    engine = ReteEngine(rules)

    try:
        for op in raw_ops:
            validate_operation(op)
            verb = op["op"]
            if verb == "assert":
                engine.assert_fact(op["id"], op["kind"], op.get("attrs") or {})
            elif verb == "modify":
                engine.modify_fact(op["id"], op.get("attrs") or {})
            elif verb == "retract":
                engine.retract_fact(op["id"])
            elif verb == "run":
                engine.run(op.get("limit", DEFAULT_LIMIT))
    except ReplayError as exc:
        if exc.code == "STEP_LIMIT":
            return engine.result("STEP_LIMIT")
        return error(exc.code)
    except (TypeError, KeyError, IndexError, ValueError, AttributeError):
        return error("BAD_FIXTURE")

    return engine.result()


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("fixture", type=str)
    parser.add_argument("--json", action="store_true",
                        help="emit JSON (also the default)")
    args = parser.parse_args(argv)

    try:
        data = json.loads(Path(args.fixture).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        result = error("BAD_FIXTURE")
    else:
        result = evaluate(data)

    print(json.dumps(result, sort_keys=True, ensure_ascii=False))
    return 1 if "error" in result else 0


if __name__ == "__main__":
    sys.exit(main())
