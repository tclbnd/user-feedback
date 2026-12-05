"""Slot-state engine: schema validation, patching, arbitration and snapshots.

The implementation follows the business contract in README.md:

* strict slot Schema validation (JSON-Schema-like scalar semantics),
* per-turn patches with keyed incremental list-of-object updates,
* confidence based arbitration with a user-confirmation lock,
* session snapshots with rollback and pruning.
"""
from __future__ import annotations

import copy
import math

# Scalar types that can be declared for an object-list item field.
SCALAR_TYPES = ("string", "integer", "number", "boolean")
SLOT_TYPES = SCALAR_TYPES + ("enum", "list_of_objects")
UPDATE_OPS = ("set", "clear", "upsert_item", "delete_item")

CONFIG_DEFAULTS = {
    "confidence_margin": 0.1,
    "min_confidence": 0.0,
    "lock_on_user_confirmed": True,
}


class SlotSchemaError(ValueError):
    """Raised when schema, config, or turn payload violates contract."""


# ---------------------------------------------------------------------------
# Small JSON-ish type helpers
# ---------------------------------------------------------------------------

def _is_bool(value):
    return isinstance(value, bool)


def _is_number(value):
    """True for finite JSON numbers; bool is deliberately not a number."""
    if isinstance(value, bool):
        return False
    if isinstance(value, int):
        return True
    if isinstance(value, float):
        return math.isfinite(value)
    return False


def _is_integer(value):
    return isinstance(value, int) and not isinstance(value, bool)


def _scalar_token(value):
    """Type-aware token used for enum matching and key uniqueness.

    JSON's type categories are used: booleans never equal numbers, strings
    never equal numbers.  ``1`` and ``1.0`` are both JSON numbers and compare
    by numeric value.
    """
    if isinstance(value, bool):
        return ("boolean", value)
    if isinstance(value, str):
        return ("string", value)
    if _is_number(value):
        return ("number", value)
    if value is None:
        return ("null", None)
    return ("unsupported", repr(value))


def _key_token(value):
    return _scalar_token(value)


# ---------------------------------------------------------------------------
# Schema validation
# ---------------------------------------------------------------------------

def _require_bool(value, where):
    if not isinstance(value, bool):
        raise SlotSchemaError(f"{where} must be a boolean")
    return value


def _require_nonnegative_int(value, where):
    if not _is_integer(value) or value < 0:
        raise SlotSchemaError(f"{where} must be a non-negative integer")
    return value


def _validate_scalar_type_name(type_name, where):
    if not isinstance(type_name, str) or type_name not in SCALAR_TYPES:
        raise SlotSchemaError(
            f"{where} must be one of {', '.join(SCALAR_TYPES)}"
        )


def validate_schema(schema):
    """Validate the slot schema; return the original mapping (not normalised)."""
    if not isinstance(schema, dict) or not schema:
        raise SlotSchemaError("schema must be a non-empty dict")
    for slot, definition in schema.items():
        if not isinstance(slot, str) or not slot:
            raise SlotSchemaError("slot names must be non-empty strings")
        if not isinstance(definition, dict):
            raise SlotSchemaError(f"slot '{slot}' definition must be a dict")
        type_name = definition.get("type")
        if not isinstance(type_name, str) or type_name not in SLOT_TYPES:
            raise SlotSchemaError(
                f"slot '{slot}' type must be one of {', '.join(SLOT_TYPES)}"
            )
        if "required" in definition:
            _require_bool(definition["required"], f"slot '{slot}' required")
        if "clearable" in definition:
            _require_bool(definition["clearable"], f"slot '{slot}' clearable")

        if type_name == "string":
            if "non_empty" in definition:
                _require_bool(
                    definition["non_empty"], f"slot '{slot}' non_empty"
                )
            min_len = definition.get("min_length")
            max_len = definition.get("max_length")
            if min_len is not None:
                _require_nonnegative_int(min_len, f"slot '{slot}' min_length")
            if max_len is not None:
                _require_nonnegative_int(max_len, f"slot '{slot}' max_length")
            if min_len is not None and max_len is not None and min_len > max_len:
                raise SlotSchemaError(
                    f"slot '{slot}' min_length must not exceed max_length"
                )
        elif type_name in ("integer", "number"):
            low = definition.get("min")
            high = definition.get("max")
            if low is not None and not _is_number(low):
                raise SlotSchemaError(
                    f"slot '{slot}' min must be a finite number"
                )
            if high is not None and not _is_number(high):
                raise SlotSchemaError(
                    f"slot '{slot}' max must be a finite number"
                )
            if low is not None and high is not None and low > high:
                raise SlotSchemaError(
                    f"slot '{slot}' min must not exceed max"
                )
        elif type_name == "enum":
            values = definition.get("values")
            if not isinstance(values, list) or not values:
                raise SlotSchemaError(
                    f"slot '{slot}' enum values must be a non-empty list"
                )
            for value in values:
                if not (
                    isinstance(value, (str, bool, int, float)) or value is None
                ):
                    raise SlotSchemaError(
                        f"slot '{slot}' enum values must be scalars"
                    )
                if isinstance(value, float) and not math.isfinite(value):
                    raise SlotSchemaError(
                        f"slot '{slot}' enum values must be finite"
                    )
        elif type_name == "list_of_objects":
            key_field = definition.get("key_field")
            item_fields = definition.get("item_fields")
            if not isinstance(key_field, str) or not key_field:
                raise SlotSchemaError(
                    f"slot '{slot}' key_field must be a non-empty string"
                )
            if not isinstance(item_fields, dict) or not item_fields:
                raise SlotSchemaError(
                    f"slot '{slot}' item_fields must be a non-empty dict"
                )
            for field, field_type in item_fields.items():
                if not isinstance(field, str) or not field:
                    raise SlotSchemaError(
                        f"slot '{slot}' item field names must be non-empty strings"
                    )
                _validate_scalar_type_name(
                    field_type, f"slot '{slot}' item field '{field}'"
                )
            if key_field not in item_fields:
                raise SlotSchemaError(
                    f"slot '{slot}' key_field '{key_field}' must be in item_fields"
                )
    return schema


def normalize_config(config):
    """Validate config and apply defaults.  Unknown keys are forbidden."""
    if config is None:
        config = {}
    if not isinstance(config, dict):
        raise SlotSchemaError("config must be a dict")
    unknown = [key for key in config if key not in CONFIG_DEFAULTS]
    if unknown:
        raise SlotSchemaError(
            f"unknown config key(s): {', '.join(map(str, unknown))}"
        )
    for key in ("confidence_margin", "min_confidence"):
        if key in config:
            value = config[key]
            if not _is_number(value) or not 0.0 <= value <= 1.0:
                raise SlotSchemaError(
                    f"config {key} must be a finite number in [0, 1]"
                )
    if "lock_on_user_confirmed" in config:
        _require_bool(
            config["lock_on_user_confirmed"], "config lock_on_user_confirmed"
        )
    result = dict(CONFIG_DEFAULTS)
    result.update(config)
    return result


def _slot_required(definition):
    return definition.get("required", False)


def _slot_clearable(definition):
    return definition.get("clearable", True)


# ---------------------------------------------------------------------------
# Slot value validation
# ---------------------------------------------------------------------------

def _validate_string(value, definition, where):
    if not isinstance(value, str):
        raise SlotSchemaError(f"{where} must be a string")
    if definition.get("non_empty", False) and value == "":
        raise SlotSchemaError(f"{where} must not be empty")
    min_len = definition.get("min_length")
    max_len = definition.get("max_length")
    if min_len is not None and len(value) < min_len:
        raise SlotSchemaError(f"{where} is shorter than min_length {min_len}")
    if max_len is not None and len(value) > max_len:
        raise SlotSchemaError(f"{where} is longer than max_length {max_len}")


def _validate_integer(value, definition, where):
    if not _is_integer(value):
        raise SlotSchemaError(f"{where} must be an integer")
    if definition.get("min") is not None and value < definition["min"]:
        raise SlotSchemaError(f"{where} is below min")
    if definition.get("max") is not None and value > definition["max"]:
        raise SlotSchemaError(f"{where} is above max")


def _validate_number(value, definition, where):
    if not _is_number(value):
        raise SlotSchemaError(f"{where} must be a finite number")
    if definition.get("min") is not None and value < definition["min"]:
        raise SlotSchemaError(f"{where} is below min")
    if definition.get("max") is not None and value > definition["max"]:
        raise SlotSchemaError(f"{where} is above max")


def _validate_enum(value, definition, where):
    tokens = {_scalar_token(item) for item in definition["values"]}
    if _scalar_token(value) not in tokens:
        raise SlotSchemaError(f"{where} is not one of the enum values")


def _validate_item_field(value, field_type, where):
    if field_type == "string":
        if not isinstance(value, str):
            raise SlotSchemaError(f"{where} must be a string")
    elif field_type == "integer":
        if not _is_integer(value):
            raise SlotSchemaError(f"{where} must be an integer")
    elif field_type == "number":
        if not _is_number(value):
            raise SlotSchemaError(f"{where} must be a finite number")
    elif field_type == "boolean":
        if not _is_bool(value):
            raise SlotSchemaError(f"{where} must be a boolean")
    else:  # pragma: no cover - schema validation prevents this
        raise SlotSchemaError(f"{where} has unsupported field type")


def _validate_object_item(item, definition, where):
    if not isinstance(item, dict):
        raise SlotSchemaError(f"{where} must be an object")
    key_field = definition["key_field"]
    item_fields = definition["item_fields"]
    if key_field not in item:
        raise SlotSchemaError(f"{where} must contain key_field '{key_field}'")
    for field, value in item.items():
        if field not in item_fields:
            raise SlotSchemaError(f"{where} has unknown item field '{field}'")
        _validate_item_field(value, item_fields[field], f"{where}.{field}")
    if item[key_field] is None:
        raise SlotSchemaError(f"{where} key_field '{key_field}' must not be null")


def _validate_object_list(value, definition, where):
    if not isinstance(value, list):
        raise SlotSchemaError(f"{where} must be a list of objects")
    seen = set()
    for index, item in enumerate(value):
        _validate_object_item(item, definition, f"{where}[{index}]")
        token = _key_token(item[definition["key_field"]])
        if token in seen:
            raise SlotSchemaError(
                f"{where} has duplicate key '{item[definition['key_field']]}'"
            )
        seen.add(token)


def validate_slot_value(slot, value, definition, where=None):
    """Validate a complete non-null slot value for the given definition."""
    where = where or f"slot '{slot}' value"
    type_name = definition["type"]
    if type_name == "string":
        _validate_string(value, definition, where)
    elif type_name == "integer":
        _validate_integer(value, definition, where)
    elif type_name == "number":
        _validate_number(value, definition, where)
    elif type_name == "boolean":
        if not _is_bool(value):
            raise SlotSchemaError(f"{where} must be a boolean")
    elif type_name == "enum":
        _validate_enum(value, definition, where)
    elif type_name == "list_of_objects":
        _validate_object_list(value, definition, where)
    else:  # pragma: no cover - schema validation prevents this
        raise SlotSchemaError(f"{where} has unsupported slot type")


# ---------------------------------------------------------------------------
# Turn protocol validation
# ---------------------------------------------------------------------------

def _validate_turn_base(turn):
    if not isinstance(turn, dict):
        raise SlotSchemaError("turn must be a dict")
    turn_id = turn.get("turn_id")
    if not isinstance(turn_id, str) or not turn_id.strip():
        raise SlotSchemaError("turn_id must be a non-empty string")
    action = turn.get("action")
    if action not in ("update", "rollback"):
        raise SlotSchemaError(f"unsupported action: {action}")
    return turn_id, action


def _normalize_update(item, schema, source, turn_id, index):
    where = f"turn '{turn_id}' update #{index}"
    if not isinstance(item, dict):
        raise SlotSchemaError(f"{where} must be a dict")
    slot = item.get("slot")
    if not isinstance(slot, str) or slot not in schema:
        raise SlotSchemaError(f"{where} refers to unknown slot '{slot}'")
    definition = schema[slot]
    op = item.get("op", "set")
    if op not in UPDATE_OPS:
        raise SlotSchemaError(f"{where} has unsupported op '{op}'")
    if op in ("upsert_item", "delete_item") and definition["type"] != "list_of_objects":
        raise SlotSchemaError(
            f"{where} op '{op}' requires a list_of_objects slot"
        )

    raw_confidence = item.get("confidence")
    if raw_confidence is None:
        if source == "model":
            raise SlotSchemaError(
                f"{where} confidence is required for model updates"
            )
        confidence = 1.0
    else:
        if not _is_number(raw_confidence) or not 0.0 <= raw_confidence <= 1.0:
            raise SlotSchemaError(
                f"{where} confidence must be a finite number in [0, 1]"
            )
        confidence = raw_confidence

    force_override = item.get("force_override", False)
    if not isinstance(force_override, bool):
        raise SlotSchemaError(f"{where} force_override must be a boolean")

    if op == "set":
        if "value" not in item:
            raise SlotSchemaError(f"{where} op 'set' requires value")
        value = item["value"]
        if value is not None:
            validate_slot_value(slot, value, definition, f"{where} value")
    elif op == "clear":
        value = None
    elif op == "upsert_item":
        if "value" not in item:
            raise SlotSchemaError(f"{where} op 'upsert_item' requires value")
        value = item["value"]
        _validate_object_item(value, definition, f"{where} value")
    else:  # delete_item
        if "key" not in item:
            raise SlotSchemaError(f"{where} op 'delete_item' requires key")
        value = item["key"]
        key_field = definition["key_field"]
        if value is None:
            raise SlotSchemaError(f"{where} delete_item key must not be null")
        _validate_item_field(
            value, definition["item_fields"][key_field], f"{where} key"
        )

    return {
        "slot": slot,
        "op": op,
        "confidence": confidence,
        "force_override": force_override,
        "value": value,
    }


# ---------------------------------------------------------------------------
# State helpers and arbitration
# ---------------------------------------------------------------------------

def _check_state_shape(state):
    if not isinstance(state, dict):
        raise SlotSchemaError("state must be a dict")
    if not isinstance(state.get("slots"), dict):
        raise SlotSchemaError("state slots must be a dict")
    if not isinstance(state.get("snapshots"), dict):
        raise SlotSchemaError("state snapshots must be a dict")
    if not isinstance(state.get("active_snapshots"), list):
        raise SlotSchemaError("state active_snapshots must be a list")


def _slot_state(state, slot):
    try:
        value = state["slots"][slot]
    except KeyError:
        raise SlotSchemaError(f"state is missing slot '{slot}'")
    if not isinstance(value, dict):
        raise SlotSchemaError(f"state slot '{slot}' must be a dict")
    return value


def _rejection_reason(slot_state, definition, update, source, config):
    if source == "model" and slot_state.get("locked", False):
        return "LOCKED_BY_USER"
    clearing = update["op"] == "clear" or (
        update["op"] == "set" and update["value"] is None
    )
    if clearing and not _slot_clearable(definition):
        return "NOT_CLEARABLE"
    if source == "model" and not update["force_override"]:
        confidence = update["confidence"]
        if confidence < config["min_confidence"]:
            return "BELOW_MIN_CONFIDENCE"
        current = slot_state.get("confidence")
        if current is not None:
            margin = config["confidence_margin"]
            if round(confidence + margin, 12) < round(current, 12):
                return "LOW_CONFIDENCE_REJECTED"
    return None


def _write_effective(slot_state, update, source, turn_id, config):
    slot_state["value"] = copy.deepcopy(update["value"])
    slot_state["confidence"] = update["confidence"]
    slot_state["source"] = source
    slot_state["updated_turn"] = turn_id
    if source == "user_confirmed" and config["lock_on_user_confirmed"]:
        slot_state["locked"] = True


def _clear_effective(slot_state, source, turn_id):
    slot_state["value"] = None
    slot_state["confidence"] = None
    slot_state["locked"] = False
    slot_state["source"] = source
    slot_state["updated_turn"] = turn_id


def _apply_item_update(slot_state, definition, update, source, turn_id, config):
    """Apply an item op that already passed the arbitration checks."""
    items = slot_state.get("value")
    if items is None:
        items = []
    items = copy.deepcopy(items)
    key_field = definition["key_field"]

    if update["op"] == "upsert_item":
        incoming = update["value"]
        token = _key_token(incoming[key_field])
        for index, existing in enumerate(items):
            if _key_token(existing[key_field]) == token:
                merged = dict(existing)
                merged.update(copy.deepcopy(incoming))
                items[index] = merged
                break
        else:
            items.append(copy.deepcopy(incoming))
    else:  # delete_item
        token = _key_token(update["value"])
        for index, existing in enumerate(items):
            if _key_token(existing[key_field]) == token:
                del items[index]
                break
        else:
            return "ITEM_NOT_FOUND"

    _write_effective(
        slot_state,
        {"value": items, "confidence": update["confidence"]},
        source,
        turn_id,
        config,
    )
    return None


def _missing_required(schema, state):
    return sorted(
        slot
        for slot, definition in schema.items()
        if _slot_required(definition)
        and _slot_state(state, slot)["value"] is None
    )


def _save_snapshot(state, turn_id):
    state["snapshots"][turn_id] = copy.deepcopy(state["slots"])
    state["active_snapshots"].append(turn_id)


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------

def _apply_turn(state, schema, config, turn):
    turn_id, action = _validate_turn_base(turn)
    seen = state.get("seen_turn_ids")
    if seen is not None and turn_id in seen:
        # Turn ids are unique across the whole session, including ids that
        # were pruned by a rollback.
        raise SlotSchemaError(f"duplicate turn_id '{turn_id}'")
    if seen is None and turn_id in state["snapshots"]:
        raise SlotSchemaError(f"duplicate turn_id '{turn_id}'")
    if seen is not None:
        seen.add(turn_id)

    if action == "update":
        source = turn.get("source")
        if source not in ("user_confirmed", "model"):
            raise SlotSchemaError(
                f"turn '{turn_id}' source must be user_confirmed or model"
            )
        updates = turn.get("updates")
        if not isinstance(updates, list):
            raise SlotSchemaError(f"turn '{turn_id}' updates must be a list")

        normalized = [
            _normalize_update(item, schema, source, turn_id, index)
            for index, item in enumerate(updates)
        ]

        events = []
        for update in normalized:
            slot = update["slot"]
            slot_state = _slot_state(state, slot)
            definition = schema[slot]
            reason = _rejection_reason(
                slot_state, definition, update, source, config
            )
            if reason is None and update["op"] in ("upsert_item", "delete_item"):
                reason = _apply_item_update(
                    slot_state, definition, update, source, turn_id, config
                )
            elif reason is None:
                if update["op"] == "clear" or (
                    update["op"] == "set" and update["value"] is None
                ):
                    _clear_effective(slot_state, source, turn_id)
                else:
                    _write_effective(slot_state, update, source, turn_id, config)
            events.append(
                {
                    "slot": slot,
                    "op": update["op"],
                    "status": "rejected" if reason else "applied",
                    "reason": reason,
                }
            )

        _save_snapshot(state, turn_id)
        return {
            "turn_id": turn_id,
            "action": "update",
            "events": events,
            "missing_required": _missing_required(schema, state),
        }

    # rollback
    target = turn.get("target_turn_id")
    if not isinstance(target, str) or not target.strip():
        raise SlotSchemaError(
            f"turn '{turn_id}' target_turn_id must be a non-empty string"
        )
    active = state["active_snapshots"]
    if target not in active or target not in state["snapshots"]:
        raise SlotSchemaError(
            f"turn '{turn_id}' target '{target}' is not an active snapshot"
        )

    index = active.index(target)
    pruned = list(active[index + 1:])
    for pruned_id in pruned:
        state["snapshots"].pop(pruned_id, None)
    state["active_snapshots"] = list(active[:index + 1])
    state["slots"] = copy.deepcopy(state["snapshots"][target])
    _save_snapshot(state, turn_id)

    return {
        "turn_id": turn_id,
        "action": "rollback",
        "restored_from": target,
        "pruned_turns": pruned,
        "missing_required": _missing_required(schema, state),
    }


def apply_turn(state: dict, schema: dict, config: dict, turn: dict) -> dict:
    """Apply one turn to ``state`` in place and return its audit record."""
    validate_schema(schema)
    cfg = normalize_config(config)
    _check_state_shape(state)
    return _apply_turn(state, schema, cfg, turn)


def replay_session(schema: dict, turns: list, config: dict | None = None) -> dict:
    """Replay a whole session and return its audit and final slot state."""
    validate_schema(schema)
    cfg = normalize_config(config)
    if not isinstance(turns, list):
        raise SlotSchemaError("turns must be a list")

    # Turn ids must be unique across the whole session; fail before mutating.
    seen = set()
    for turn in turns:
        turn_id, _ = _validate_turn_base(turn)
        if turn_id in seen:
            raise SlotSchemaError(f"duplicate turn_id '{turn_id}'")
        seen.add(turn_id)

    state = {
        "slots": {
            slot: {
                "value": None,
                "locked": False,
                "confidence": None,
                "source": None,
                "updated_turn": None,
            }
            for slot in sorted(schema)
        },
        "snapshots": {},
        "active_snapshots": [],
        "seen_turn_ids": set(),
    }
    turn_logs = [_apply_turn(state, schema, cfg, turn) for turn in turns]
    missing = _missing_required(schema, state)
    return {
        "op": "replay",
        "turns": turn_logs,
        "final_slots": copy.deepcopy(
            {slot: state["slots"][slot] for slot in sorted(state["slots"])}
        ),
        "missing_required": missing,
        "ready": not missing,
        "active_snapshots": list(state["active_snapshots"]),
    }


def evaluate_case(payload: dict) -> dict:
    """Evaluate one case payload and return the top-level report."""
    if (
        not isinstance(payload, dict)
        or not isinstance(payload.get("name"), str)
        or not payload["name"].strip()
    ):
        raise SlotSchemaError("case name must be non-empty string")
    ops = payload.get("operations")
    if not isinstance(ops, list) or not ops:
        raise SlotSchemaError("operations must be non-empty list")
    results = []
    for item in ops:
        if not isinstance(item, dict):
            raise SlotSchemaError("operation must be a dict")
        if item.get("op") != "replay":
            raise SlotSchemaError("only replay op is supported")
        if "schema" not in item:
            raise SlotSchemaError("replay operation requires schema")
        if "turns" not in item:
            raise SlotSchemaError("replay operation requires turns")
        results.append(
            replay_session(item["schema"], item["turns"], item.get("config"))
        )
    return {
        "name": payload["name"],
        "valid": True,
        "results": results,
        "error": None,
    }
