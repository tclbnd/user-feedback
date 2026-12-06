"""Turn state for streamed voice replies that the caller may interrupt."""

DEFAULT_AUDIO = {"sample_rate": 24000, "channels": 1, "sample_width": 2}
EVENT_TYPES = ("response.start", "text.delta", "response.done", "playback",
               "tool.call", "tool.result", "speech", "user.message")


class CaseError(ValueError):
    """Invalid input document."""


def load_case(doc):
    if not isinstance(doc, dict) or not doc.get("name"):
        raise CaseError("case needs a name")
    events = doc.get("events")
    if not isinstance(events, list) or not events:
        raise CaseError("events must be a non-empty list")
    for i, ev in enumerate(events):
        if not isinstance(ev, dict) or ev.get("type") not in EVENT_TYPES:
            raise CaseError(f"events[{i}]: unknown event")
    audio = dict(DEFAULT_AUDIO, **doc.get("audio", {}))
    return doc["name"], audio, doc.get("min_barge_ms", 300), doc.get("context", []), events


def _message(mid, role, status, text):
    return {"type": "message", "id": mid, "role": role, "status": status, "text": text, "audio_end_ms": None}


class Session:
    def __init__(self, audio, min_ms, context):
        self.bytes_per_ms = audio["sample_rate"] * audio["sample_width"] / 1000
        self.min_ms = min_ms
        self.items = [_message(c["id"], c["role"], "completed", c["text"]) for c in context]
        self.responses, self.calls = {}, {}
        self.handled = set()
        self.barge_ins, self.cancelled, self.ignored = [], [], []

    def apply(self, index, ev):
        getattr(self, "on_" + ev["type"].replace(".", "_"))(index, ev)

    def on_response_start(self, index, ev):
        item = _message(ev["response_id"], "assistant", "in_progress", "")
        self.items.append(item)
        self.responses[ev["response_id"]] = {"item": item, "audio_ms": 0, "played_ms": 0, "done": False}

    def on_text_delta(self, index, ev):
        resp = self.responses[ev["response_id"]]
        resp["item"]["text"] += ev["text"]
        resp["audio_ms"] += ev["audio_ms"]

    def on_response_done(self, index, ev):
        resp = self.responses[ev["response_id"]]
        resp["done"] = True
        if resp["item"]["status"] == "in_progress":
            resp["item"]["status"] = "completed"

    def on_playback(self, index, ev):
        self.responses[ev["response_id"]]["played_ms"] = ev["bytes"] / self.bytes_per_ms

    def on_tool_call(self, index, ev):
        call = {"id": ev["call_id"], "response_id": ev.get("response_id"), "status": "in_progress", "item": None}
        if call["response_id"]:
            call["item"] = {"type": "function_call", "id": ev["call_id"], "name": ev["name"], "status": "in_progress"}
            self.items.append(call["item"])
        self.calls[ev["call_id"]] = call

    def on_tool_result(self, index, ev):
        call = self.calls[ev["call_id"]]
        call["status"] = "completed"
        if call["item"]:
            call["item"]["status"] = "completed"
            self.items.append({"type": "function_call_output", "id": call["id"], "output": ev["output"]})

    def on_user_message(self, index, ev):
        self.items.append(_message(ev["id"], "user", "completed", ev["text"]))

    def on_speech(self, index, ev):
        if ev["event_id"] in self.handled:
            self.ignored.append({"index": index, "type": "speech", "reason": "DUPLICATE"})
        elif ev["speech_ms"] <= self.min_ms:
            self.ignored.append({"index": index, "type": "speech", "reason": "TOO_SHORT"})
        else:
            live = [rid for rid, resp in self.responses.items() if not resp["done"]]
            if not live:
                self.ignored.append({"index": index, "type": "speech", "reason": "NO_ACTIVE_RESPONSE"})
                return
            self.handled.add(ev["event_id"])
            self.truncate(live[-1])
            self.barge_ins.append({"event_id": ev["event_id"], "response_ids": [live[-1]]})

    def truncate(self, rid):
        resp = self.responses[rid]
        item = resp["item"]
        played = min(int(resp["played_ms"]), resp["audio_ms"])
        data = item["text"].encode("utf-8")
        keep = len(data) * played // resp["audio_ms"] if resp["audio_ms"] else 0
        item.update(status="truncated", text=data[:keep].decode("utf-8", "ignore"), audio_end_ms=played)
        resp["done"] = True
        for call in self.calls.values():
            if call["response_id"] == rid and call["status"] == "in_progress":
                call["status"] = "cancelled"
                call["item"]["status"] = "cancelled"
                self.cancelled.append(call["id"])

    def report(self):
        return {"context": self.items, "barge_ins": self.barge_ins,
                "cancelled_calls": self.cancelled, "ignored": self.ignored}


def evaluate_case(doc):
    name, audio, min_ms, context, events = load_case(doc)
    session = Session(audio, min_ms, context)
    for index, ev in enumerate(events):
        session.apply(index, ev)
    return {"name": name, "valid": True, "error": None, **session.report()}
