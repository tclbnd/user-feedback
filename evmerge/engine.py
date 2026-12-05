"""Join the blocks in a sequential message event stream."""
import json

EVENT_TYPES = ("ping", "message_start", "content_block_start", "content_block_delta",
               "content_block_stop", "message_delta", "message_stop")
DELTA_FIELDS = {"text_delta": "text", "reasoning_delta": "reasoning", "input_json_delta": "partial_json"}


class StreamSchemaError(ValueError):
    """Invalid stream document."""


class ProtocolError(Exception):
    def __init__(self, code):
        super().__init__(code)
        self.code = code


def validate_event(ev, i):
    if not isinstance(ev, dict) or ev.get("type") not in EVENT_TYPES:
        raise StreamSchemaError(f"unknown event at index {i}")


def validate_case(payload):
    name, events = payload["name"], payload["events"]
    if not name or not isinstance(events, list) or not events:
        raise StreamSchemaError("expected a named event list")
    return name, events


def parse_tool_input(text):
    value = json.loads(text or "{}")
    if not isinstance(value, dict):
        raise ValueError("expected a tool input object")
    return value


class Assembler:
    def __init__(self):
        self.message = None
        self.current = None
        self.blocks = []
        self.tool_buffer = ""
        self.stopped = False

    def feed(self, ev):
        kind = ev["type"]
        if kind == "message_start":
            start = ev["message"]
            self.message = dict(id=start["id"], model=start["model"], usage=dict(start["usage"]),
                                stop_reason=None, stop_sequence=None)
        elif kind != "ping":
            if self.message is None:
                raise ProtocolError("MISSING_MESSAGE_START")
            if kind == "message_delta":
                self._message_delta(ev)
            elif kind == "message_stop":
                self.stopped = True
            else:
                self._block_event(kind, ev)

    def _block_event(self, kind, ev):
        if kind == "content_block_start":
            self.current = dict(ev["content_block"], index=ev["index"])
            self.tool_buffer = ""
        elif self.current is None:
            raise ProtocolError("UNKNOWN_BLOCK")
        elif kind == "content_block_delta":
            delta = ev["delta"]
            field = DELTA_FIELDS[delta["type"]]
            if field == "partial_json" and self.current["type"] == "tool_use":
                self.tool_buffer += delta[field]
            elif field == self.current["type"]:
                self.current[field] += delta[field]
            else:
                raise ProtocolError("DELTA_TYPE_MISMATCH")
        else:
            if self.current["type"] == "tool_use":
                self.current["input"] = parse_tool_input(self.tool_buffer)
            self.blocks.append(self.current)
            self.current = None

    def _message_delta(self, ev):
        self.message["usage"]["output_tokens"] = ev["usage"]["output_tokens"]
        self.message.update(stop_reason=ev["delta"].get("stop_reason"), stop_sequence=ev["delta"].get("stop_sequence"))

    def result(self):
        return dict(self.message, content=self.blocks)


def assemble(events):
    asm = Assembler()
    for i, event in enumerate(events):
        validate_event(event, i)
        try:
            asm.feed(event)
        except ProtocolError as err:
            return "error", err.code, i, None
        if asm.stopped:
            return "complete", None, None, asm.result()
    return "error", "TRUNCATED", len(events), None


def evaluate_case(payload):
    name, events = validate_case(payload)
    status, code, index, message = assemble(events)
    return dict(name=name, valid=True, error=None, status=status, error_code=code, error_index=index, message=message)
