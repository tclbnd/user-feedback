"""Merge an ordered sequence of decoded Server-Sent Events.

The stream follows the WHATWG HTML SSE event ordering model: events are
processed in delivery order, but content blocks are multiplexed by their
``index``.  In particular, two ``tool_use`` blocks may have interleaved
``input_json_delta`` events, so mutable merge state must be kept per block
rather than in one "current block" slot.

Tool argument fragments are RFC 8259 JSON text.  A fragment need not be a
complete JSON value; the complete per-block buffer is parsed when the block
is stopped.
"""

import json

EVENT_TYPES = (
    "ping",
    "message_start",
    "content_block_start",
    "content_block_delta",
    "content_block_stop",
    "message_delta",
    "message_stop",
)
DELTA_FIELDS = {
    "text_delta": "text",
    "reasoning_delta": "reasoning",
    "input_json_delta": "partial_json",
}
STOP_REASONS = frozenset(
    ("end_turn", "max_tokens", "stop_sequence", "tool_use")
)


class StreamSchemaError(ValueError):
    """Invalid stream document or event shape."""


class ProtocolError(Exception):
    def __init__(self, code):
        super().__init__(code)
        self.code = code


def _is_non_negative_int(value):
    # bool is a subclass of int, but the contract explicitly excludes it.
    return isinstance(value, int) and not isinstance(value, bool) and value >= 0


def _require_string(value, description, *, non_empty=False):
    if not isinstance(value, str) or (non_empty and not value):
        raise StreamSchemaError(f"{description} must be a string"
                                + ("" if not non_empty else " and be non-empty"))
    return value


def _reject_json_constant(value):
    raise ValueError(f"RFC 8259 JSON does not allow constant {value}")


def _reject_duplicate_keys(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"duplicate JSON object key: {key!r}")
        result[key] = value
    return result


def validate_case(payload):
    if not isinstance(payload, dict):
        raise StreamSchemaError("stream case must be a JSON object")
    name = payload.get("name")
    events = payload.get("events")
    if not isinstance(name, str) or not name:
        raise StreamSchemaError("expected a non-empty case name")
    if not isinstance(events, list) or not events:
        raise StreamSchemaError("expected a non-empty event list")
    return name, events


def validate_event(ev, i):
    if not isinstance(ev, dict):
        raise StreamSchemaError(f"event at index {i} must be an object")

    kind = ev.get("type")
    if kind not in EVENT_TYPES:
        raise StreamSchemaError(f"unknown event type at index {i}: {kind!r}")

    if kind in ("ping", "message_stop"):
        if set(ev) != {"type"}:
            raise StreamSchemaError(f"{kind} event at index {i} has extra fields")
        return

    if kind == "message_start":
        if set(ev) != {"type", "message"}:
            raise StreamSchemaError(f"message_start at index {i} has invalid fields")
        message = ev.get("message")
        if not isinstance(message, dict):
            raise StreamSchemaError(f"message_start at index {i} requires a message object")
        _require_string(message.get("id"), f"message_start[{i}].message.id", non_empty=True)
        _require_string(message.get("model"), f"message_start[{i}].message.model", non_empty=True)
        usage = message.get("usage")
        if not isinstance(usage, dict):
            raise StreamSchemaError(f"message_start[{i}].message.usage must be an object")
        if not _is_non_negative_int(usage.get("input_tokens")):
            raise StreamSchemaError(f"message_start[{i}].usage.input_tokens must be a non-negative integer")
        if not _is_non_negative_int(usage.get("output_tokens")):
            raise StreamSchemaError(f"message_start[{i}].usage.output_tokens must be a non-negative integer")
        return

    if kind == "content_block_start":
        if set(ev) != {"type", "index", "content_block"}:
            raise StreamSchemaError(f"content_block_start at index {i} has invalid fields")
        if not _is_non_negative_int(ev.get("index")):
            raise StreamSchemaError(f"content_block_start[{i}].index must be a non-negative integer")
        block = ev.get("content_block")
        if not isinstance(block, dict):
            raise StreamSchemaError(f"content_block_start[{i}].content_block must be an object")
        block_type = block.get("type")
        if block_type == "text":
            _require_string(block.get("text"), f"text block {ev['index']}.text")
        elif block_type == "reasoning":
            _require_string(block.get("reasoning"), f"reasoning block {ev['index']}.reasoning")
        elif block_type == "tool_use":
            _require_string(block.get("id"), f"tool block {ev['index']}.id", non_empty=True)
            _require_string(block.get("name"), f"tool block {ev['index']}.name", non_empty=True)
            if not isinstance(block.get("input"), dict):
                raise StreamSchemaError(f"tool block {ev['index']}.input must be an object")
        else:
            raise StreamSchemaError(f"content_block_start[{i}] has unknown block type: {block_type!r}")
        return

    if kind == "content_block_delta":
        if set(ev) != {"type", "index", "delta"}:
            raise StreamSchemaError(f"content_block_delta at index {i} has invalid fields")
        if not _is_non_negative_int(ev.get("index")):
            raise StreamSchemaError(f"content_block_delta[{i}].index must be a non-negative integer")
        delta = ev.get("delta")
        if not isinstance(delta, dict):
            raise StreamSchemaError(f"content_block_delta[{i}].delta must be an object")
        delta_type = delta.get("type")
        field = DELTA_FIELDS.get(delta_type)
        if field is None:
            raise StreamSchemaError(f"content_block_delta[{i}] has unknown delta type: {delta_type!r}")
        _require_string(delta.get(field), f"delta {delta_type}[{i}].{field}")
        return

    if kind == "content_block_stop":
        if set(ev) != {"type", "index"}:
            raise StreamSchemaError(f"content_block_stop at index {i} has invalid fields")
        if not _is_non_negative_int(ev.get("index")):
            raise StreamSchemaError(f"content_block_stop[{i}].index must be a non-negative integer")
        return

    # message_delta
    if set(ev) != {"type", "delta", "usage"}:
        raise StreamSchemaError(f"message_delta at index {i} has invalid fields")
    delta = ev.get("delta")
    usage = ev.get("usage")
    if not isinstance(delta, dict):
        raise StreamSchemaError(f"message_delta[{i}].delta must be an object")
    if not isinstance(usage, dict):
        raise StreamSchemaError(f"message_delta[{i}].usage must be an object")
    if not _is_non_negative_int(usage.get("output_tokens")):
        raise StreamSchemaError(f"message_delta[{i}].usage.output_tokens must be a non-negative integer")

    stop_reason = delta.get("stop_reason")
    if stop_reason is not None and stop_reason not in STOP_REASONS:
        raise StreamSchemaError(f"message_delta[{i}] has invalid stop_reason: {stop_reason!r}")
    stop_sequence = delta.get("stop_sequence")
    if stop_sequence is not None and not isinstance(stop_sequence, str):
        raise StreamSchemaError(f"message_delta[{i}].stop_sequence must be a string or null")


def parse_tool_input(text):
    """Parse one complete tool-input buffer using strict RFC 8259 rules."""
    if not isinstance(text, str):
        raise ValueError("tool input buffer must be a string")
    try:
        value = json.loads(
            text or "{}",
            object_pairs_hook=_reject_duplicate_keys,
            parse_constant=_reject_json_constant,
        )
    except ValueError as exc:
        raise ValueError(f"invalid tool input JSON: {exc}") from exc
    if not isinstance(value, dict):
        raise ValueError("tool input must be a JSON object")
    return value


class Assembler:
    def __init__(self):
        self.message = None
        # index -> per-block merge state.  Keeping state by index is what
        # allows interleaved blocks/tool calls to remain independent.
        self.blocks = {}
        self.phase = "before_start"
        self.message_delta_count = 0
        self.stopped = False

    def feed(self, ev):
        kind = ev["type"]

        # Heartbeats/comments carry no message state and may appear anywhere.
        if kind == "ping":
            return

        if kind == "message_start":
            if self.message is not None:
                raise ProtocolError("DUPLICATE_MESSAGE_START")
            start = ev["message"]
            self.message = {
                "id": start["id"],
                "model": start["model"],
                "stop_reason": None,
                "stop_sequence": None,
                "usage": {
                    "input_tokens": start["usage"]["input_tokens"],
                    "output_tokens": start["usage"]["output_tokens"],
                },
            }
            self.phase = "blocks"
            self.stopped = False
            return

        if self.message is None:
            raise ProtocolError("MISSING_MESSAGE_START")

        if self.phase == "stopped":
            raise ProtocolError("LATE_EVENT")

        if kind == "message_stop":
            self._finish_message()
            self.phase = "stopped"
            self.stopped = True
            return

        if kind == "message_delta":
            # The README contract is: blocks, then one or more message deltas,
            # then message_stop.  Every block must therefore be closed before
            # the message-level usage/stop snapshot is accepted.
            if self.phase == "blocks":
                for state in self.blocks.values():
                    if not state["closed"]:
                        raise ProtocolError("UNCLOSED_BLOCK")
            self._message_delta(ev)
            self.message_delta_count += 1
            self.phase = "message_deltas"
            return

        if self.phase == "message_deltas":
            raise ProtocolError("OUT_OF_ORDER")

        self._block_event(kind, ev)

    def _validate_stop_pairing(self):
        reason = self.message["stop_reason"]
        sequence = self.message["stop_sequence"]
        if reason == "stop_sequence":
            if sequence is None:
                raise ProtocolError("STOP_REASON_MISMATCH")
        elif reason is not None and sequence is not None:
            raise ProtocolError("STOP_REASON_MISMATCH")

    def _finish_message(self):
        for state in self.blocks.values():
            if not state["closed"]:
                raise ProtocolError("UNCLOSED_BLOCK")

        if self.message_delta_count == 0 or self.message["stop_reason"] is None:
            raise ProtocolError("MISSING_STOP_REASON")

        self._validate_stop_pairing()

    def _message_delta(self, ev):
        delta = ev["delta"]
        reason = delta.get("stop_reason")
        sequence = delta.get("stop_sequence")

        new_output_tokens = ev["usage"]["output_tokens"]
        previous_output_tokens = self.message["usage"]["output_tokens"]
        if new_output_tokens < previous_output_tokens:
            raise ProtocolError("USAGE_REGRESSED")
        # usage.output_tokens is a cumulative snapshot, not a per-delta count.
        self.message["usage"]["output_tokens"] = new_output_tokens

        # Null means "no new value" in a merged delta; it must not erase a
        # previously received non-null stop field.
        if reason is not None:
            self.message["stop_reason"] = reason
        if sequence is not None:
            self.message["stop_sequence"] = sequence

        # Validate the merged snapshot, allowing stop_reason and
        # stop_sequence to arrive in separate non-null updates.
        self._validate_stop_pairing()

    def _block_event(self, kind, ev):
        index = ev["index"]

        if kind == "content_block_start":
            if index in self.blocks:
                raise ProtocolError("DUPLICATE_BLOCK_INDEX")

            block = ev["content_block"]
            block_type = block["type"]
            state = {
                "index": index,
                "type": block_type,
                "closed": False,
                "tool_buffer": "",
            }
            if block_type == "text":
                state["text"] = block["text"]
            elif block_type == "reasoning":
                state["reasoning"] = block["reasoning"]
            else:
                state["id"] = block["id"]
                state["name"] = block["name"]
                state["input"] = block["input"]
            self.blocks[index] = state
            return

        state = self.blocks.get(index)
        if state is None:
            raise ProtocolError("UNKNOWN_BLOCK")
        if state["closed"]:
            raise ProtocolError("BLOCK_CLOSED")

        if kind == "content_block_delta":
            delta = ev["delta"]
            delta_type = delta["type"]
            block_type = state["type"]

            if block_type == "text":
                if delta_type != "text_delta":
                    raise ProtocolError("DELTA_TYPE_MISMATCH")
                state["text"] += delta["text"]
            elif block_type == "reasoning":
                if delta_type != "reasoning_delta":
                    raise ProtocolError("DELTA_TYPE_MISMATCH")
                state["reasoning"] += delta["reasoning"]
            else:
                if delta_type != "input_json_delta":
                    raise ProtocolError("DELTA_TYPE_MISMATCH")
                # Independent buffer for this exact block index.
                state["tool_buffer"] += delta["partial_json"]
            return

        # content_block_stop
        if state["type"] == "tool_use":
            try:
                state["input"] = parse_tool_input(state["tool_buffer"])
            except ValueError as exc:
                raise ProtocolError("INVALID_TOOL_INPUT") from exc

        state["closed"] = True

    def result(self):
        content = []
        for index in sorted(self.blocks):
            state = self.blocks[index]
            item = {"index": index, "type": state["type"]}

            if state["type"] == "text":
                item["text"] = state["text"]
            elif state["type"] == "reasoning":
                item["reasoning"] = state["reasoning"]
            else:
                item["id"] = state["id"]
                item["name"] = state["name"]
                item["input"] = state["input"]

            content.append(item)

        return {
            "id": self.message["id"],
            "model": self.message["model"],
            "stop_reason": self.message["stop_reason"],
            "stop_sequence": self.message["stop_sequence"],
            "usage": {
                "input_tokens": self.message["usage"]["input_tokens"],
                "output_tokens": self.message["usage"]["output_tokens"],
            },
            "content": content,
        }


def assemble(events):
    assembler = Assembler()
    for i, event in enumerate(events):
        validate_event(event, i)
        try:
            assembler.feed(event)
        except ProtocolError as err:
            return "error", err.code, i, None

    if assembler.phase == "stopped":
        return "complete", None, None, assembler.result()
    return "error", "TRUNCATED", len(events), None


def evaluate_case(payload):
    name, events = validate_case(payload)
    status, code, index, message = assemble(events)
    return {
        "name": name,
        "valid": True,
        "error": None,
        "status": status,
        "error_code": code,
        "error_index": index,
        "message": message,
    }
