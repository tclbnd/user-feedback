"""Turn state for streamed voice replies that the caller may interrupt.

The state machine models the two Realtime API primitives described in the
repository README:

* ``conversation.item.truncate`` -- a barge-in confirms how much of the
  assistant audio the caller actually heard (``audio_end_ms``).  The reply
  item keeps only the codepoints whose per-delta audio slots fall inside that
  prefix and is reported as ``truncated``; a reply whose prefix is empty is
  removed from the conversation because the caller never heard it.
* ``response.cancel`` -- every call still in progress on the truncated reply
  is cancelled together with its ``parent`` sub-calls.  Results (and any
  later events) referencing cancelled calls or the truncated reply are late
  events: they are recorded in ``ignored`` with ``LATE_EVENT`` and never write
  items into the conversation context.
"""

DEFAULT_AUDIO = {"sample_rate": 24000, "channels": 1, "sample_width": 2}
AUDIO_SAMPLE_RATES = (8000, 16000, 24000, 48000)
AUDIO_CHANNELS = (1, 2)
AUDIO_SAMPLE_WIDTHS = (1, 2, 4)
MIN_BARGE_MS_RANGE = (0, 2000)

EVENT_TYPES = ("response.start", "text.delta", "response.done", "playback",
               "tool.call", "tool.result", "speech", "user.message")

LATE_REASON = "LATE_EVENT"


class CaseError(ValueError):
    """Invalid input document."""


def _is_number(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _require_str(ev, key, index):
    value = ev.get(key)
    if not isinstance(value, str) or not value:
        raise CaseError(f"events[{index}]: {ev.get('type')} needs a non-empty string {key}")
    return value


def _require_number(ev, key, index, minimum):
    value = ev.get(key)
    if not _is_number(value) or value < minimum:
        raise CaseError(f"events[{index}]: {ev.get('type')} needs {key} >= {minimum}")
    return value


def load_case(doc):
    if not isinstance(doc, dict):
        raise CaseError("case document must be an object")
    name = doc.get("name")
    if not isinstance(name, str) or not name:
        raise CaseError("case needs a non-empty name")
    events = doc.get("events")
    if not isinstance(events, list) or not events:
        raise CaseError("events must be a non-empty list")

    audio_doc = doc.get("audio") or {}
    if not isinstance(audio_doc, dict):
        raise CaseError("audio must be an object")
    audio = dict(DEFAULT_AUDIO, **audio_doc)
    if audio["sample_rate"] not in AUDIO_SAMPLE_RATES:
        raise CaseError(f"audio.sample_rate must be one of {AUDIO_SAMPLE_RATES}")
    if audio["channels"] not in AUDIO_CHANNELS:
        raise CaseError(f"audio.channels must be one of {AUDIO_CHANNELS}")
    if audio["sample_width"] not in AUDIO_SAMPLE_WIDTHS:
        raise CaseError(f"audio.sample_width must be one of {AUDIO_SAMPLE_WIDTHS}")

    min_ms = doc.get("min_barge_ms", 300)
    lo, hi = MIN_BARGE_MS_RANGE
    if not _is_number(min_ms) or not (lo <= min_ms <= hi):
        raise CaseError(f"min_barge_ms must be a number in [{lo}, {hi}]")

    context = doc.get("context") or []
    if not isinstance(context, list):
        raise CaseError("context must be a list")
    for i, item in enumerate(context):
        if not isinstance(item, dict):
            raise CaseError(f"context[{i}] must be an object")
        if not isinstance(item.get("id"), str) or not item["id"]:
            raise CaseError(f"context[{i}] needs a non-empty id")
        if item.get("role") not in ("user", "assistant"):
            raise CaseError(f"context[{i}].role must be 'user' or 'assistant'")
        if not isinstance(item.get("text"), str):
            raise CaseError(f"context[{i}].text must be a string")

    # Message ids (seed context ids, response.start ids and user.message ids)
    # and call ids each occupy their own uniqueness namespace; every reference
    # must point at an entity declared by an earlier event.
    message_ids = {item["id"] for item in context}
    response_ids = set()
    call_ids = set()

    for i, ev in enumerate(events):
        if not isinstance(ev, dict) or ev.get("type") not in EVENT_TYPES:
            raise CaseError(f"events[{i}]: unknown event")
        kind = ev["type"]

        if kind == "response.start":
            rid = _require_str(ev, "response_id", i)
            if rid in message_ids:
                raise CaseError(f"events[{i}]: duplicate message id {rid!r}")
            message_ids.add(rid)
            response_ids.add(rid)

        elif kind == "user.message":
            mid = _require_str(ev, "id", i)
            if mid in message_ids:
                raise CaseError(f"events[{i}]: duplicate message id {mid!r}")
            if not isinstance(ev.get("text"), str):
                raise CaseError(f"events[{i}]: user.message needs string text")
            message_ids.add(mid)

        elif kind == "tool.call":
            cid = _require_str(ev, "call_id", i)
            if cid in call_ids:
                raise CaseError(f"events[{i}]: duplicate call_id {cid!r}")
            _require_str(ev, "name", i)
            rid = ev.get("response_id")
            parent = ev.get("parent")
            if rid is None and parent is None:
                raise CaseError(f"events[{i}]: tool.call needs response_id or parent")
            if rid is not None:
                _require_str(ev, "response_id", i)
                if rid not in response_ids:
                    raise CaseError(f"events[{i}]: undeclared response_id {rid!r}")
            if parent is not None:
                _require_str(ev, "parent", i)
                if parent not in call_ids:
                    raise CaseError(f"events[{i}]: undeclared parent call_id {parent!r}")
            call_ids.add(cid)

        elif kind in ("text.delta", "response.done", "playback"):
            rid = _require_str(ev, "response_id", i)
            if rid not in response_ids:
                raise CaseError(f"events[{i}]: undeclared response_id {rid!r}")
            if kind == "text.delta":
                if not isinstance(ev.get("text"), str):
                    raise CaseError(f"events[{i}]: text.delta needs string text")
                _require_number(ev, "audio_ms", i, 1)
            elif kind == "playback":
                _require_number(ev, "bytes", i, 0)

        elif kind == "tool.result":
            cid = _require_str(ev, "call_id", i)
            if cid not in call_ids:
                raise CaseError(f"events[{i}]: tool.result references undeclared call_id {cid!r}")
            if "output" not in ev:
                raise CaseError(f"events[{i}]: tool.result needs output")

        elif kind == "speech":
            _require_str(ev, "event_id", i)
            _require_number(ev, "speech_ms", i, 0)

    return name, audio, min_ms, context, events


def _message(mid, role, status, text):
    return {"type": "message", "id": mid, "role": role, "status": status, "text": text, "audio_end_ms": None}


class Session:
    def __init__(self, audio, min_ms, context):
        # PCM byte rate: sample rate * channel count * bytes per sample.
        self.bytes_per_ms = (audio["sample_rate"]
                             * audio["channels"]
                             * audio["sample_width"] / 1000)
        self.min_ms = min_ms
        self.items = [_message(c["id"], c["role"], "completed", c["text"]) for c in context]
        # response_id -> replay state
        self.responses = {}
        # call_id -> call state; direct calls carry a context item while
        # parent sub-calls never appear in the context.
        self.calls = {}
        # speech event ids already adjudicated, for event_id idempotency.
        self.seen_speech = set()
        self.barge_ins, self.cancelled, self.ignored = [], [], []

    def apply(self, index, ev):
        getattr(self, "on_" + ev["type"].replace(".", "_"))(index, ev)

    # -- helpers ---------------------------------------------------------

    def _ignore(self, index, ev, reason):
        self.ignored.append({"index": index, "type": ev["type"], "reason": reason})

    @staticmethod
    def _is_active(resp):
        """Started, not truncated, and still generating or still playing."""
        if resp["truncated"]:
            return False
        if not resp["completed"]:
            return True
        # response.done only marks generation finished; confirmed playback
        # can still lag behind the generated audio duration.
        return resp["played_ms"] < resp["audio_ms"]

    @staticmethod
    def _heard_text(deltas, cut_ms):
        """Prefix of the deltas audible at ``cut_ms``.

        Codepoints are uniformly distributed inside each delta's
        ``audio_ms`` window; a slot whose time has not been reached is
        discarded (floor division keeps only fully reached codepoints, so the
        unheard suffix can never leak into the next turn's context).
        """
        kept = []
        remaining = cut_ms
        for text, duration in deltas:
            count = len(text)
            if remaining >= duration:
                kept.append(text)
                remaining -= duration
                continue
            if duration > 0:
                prefix_count = count * remaining // duration
            else:
                prefix_count = count
            if prefix_count:
                kept.append(text[:prefix_count])
            break
        return "".join(kept)

    def _remove_item(self, item):
        self.items = [existing for existing in self.items if existing is not item]

    def _cancel_call_tree(self, rid):
        """Cancel every in-progress direct call of ``rid`` and its sub-calls."""
        roots = [cid for cid, call in self.calls.items()
                 if call["response_id"] == rid and call["status"] == "in_progress"]
        visited = set()
        stack = list(roots)
        while stack:
            cid = stack.pop()
            if cid in visited:
                continue
            visited.add(cid)
            call = self.calls[cid]
            if call["status"] == "in_progress":
                call["status"] = "cancelled"
                if call["item"] is not None:
                    call["item"]["status"] = "cancelled"
                    self._remove_item(call["item"])
                self.cancelled.append(cid)
            for child_id, child in self.calls.items():
                if child.get("parent") == cid and child_id not in visited:
                    stack.append(child_id)

    def _truncate_response(self, rid):
        resp = self.responses[rid]
        resp["truncated"] = True
        cut = min(int(resp["played_ms"]), resp["audio_ms"]) if resp["audio_ms"] else 0
        heard = self._heard_text(resp["deltas"], cut)
        item = resp["item"]
        item.update(status="truncated", text=heard, audio_end_ms=cut)
        if not heard:
            # A reply the caller never heard has no place in the context.
            self._remove_item(item)
        self._cancel_call_tree(rid)

    # -- event handlers --------------------------------------------------

    def on_response_start(self, index, ev):
        rid = ev["response_id"]
        item = _message(rid, "assistant", "in_progress", "")
        self.items.append(item)
        self.responses[rid] = {
            "item": item,
            "deltas": [],
            "audio_ms": 0,
            "played_ms": 0.0,
            "completed": False,
            "truncated": False,
        }

    def on_text_delta(self, index, ev):
        resp = self.responses[ev["response_id"]]
        if resp["truncated"] or resp["completed"]:
            self._ignore(index, ev, LATE_REASON)
            return
        text = ev["text"]
        duration = ev["audio_ms"]
        resp["item"]["text"] += text
        resp["deltas"].append((text, duration))
        resp["audio_ms"] += duration

    def on_response_done(self, index, ev):
        resp = self.responses[ev["response_id"]]
        if resp["truncated"] or resp["completed"]:
            self._ignore(index, ev, LATE_REASON)
            return
        resp["completed"] = True
        if resp["item"]["status"] == "in_progress":
            resp["item"]["status"] = "completed"

    def on_playback(self, index, ev):
        resp = self.responses[ev["response_id"]]
        if resp["truncated"]:
            self._ignore(index, ev, LATE_REASON)
            return
        # playback.bytes is cumulative confirmed PCM bytes; the newest report
        # is the current playback position.
        resp["played_ms"] = ev["bytes"] / self.bytes_per_ms

    def on_tool_call(self, index, ev):
        cid = ev["call_id"]
        parent = ev.get("parent")
        rid = ev.get("response_id")

        if parent is not None:
            parent_call = self.calls.get(parent)
            if parent_call is None or parent_call["status"] == "cancelled":
                self._ignore(index, ev, LATE_REASON)
                return
            self.calls[cid] = {"id": cid, "name": ev["name"],
                               "response_id": None, "parent": parent,
                               "status": "in_progress", "item": None}
            return

        resp = self.responses.get(rid)
        if resp is None or resp["truncated"] or resp["completed"]:
            self._ignore(index, ev, LATE_REASON)
            return
        item = {"type": "function_call", "id": cid, "name": ev["name"],
                "status": "in_progress"}
        self.items.append(item)
        self.calls[cid] = {"id": cid, "name": ev["name"],
                           "response_id": rid, "parent": None,
                           "status": "in_progress", "item": item}

    def on_tool_result(self, index, ev):
        call = self.calls.get(ev["call_id"])
        if call is None or call["status"] in ("cancelled", "completed"):
            # Late result for a cancelled call (response.cancel) or a repeated
            # result after completion: never write output into the context.
            self._ignore(index, ev, LATE_REASON)
            return
        call["status"] = "completed"
        if call["item"] is not None:
            call["item"]["status"] = "completed"
            self.items.append({"type": "function_call_output",
                               "id": call["id"], "output": ev["output"]})

    def on_user_message(self, index, ev):
        self.items.append(_message(ev["id"], "user", "completed", ev["text"]))

    def on_speech(self, index, ev):
        event_id = ev["event_id"]
        # Idempotent by event_id: the first delivery adjudicates the event and
        # every redelivery is a duplicate, whatever the first outcome was.
        if event_id in self.seen_speech:
            self._ignore(index, ev, "DUPLICATE")
            return
        self.seen_speech.add(event_id)

        if ev["speech_ms"] < self.min_ms:
            self._ignore(index, ev, "TOO_SHORT")
            return

        # Dict order is response.start order, which is the required
        # response_ids ordering in the barge-in report.
        live = [rid for rid, resp in self.responses.items() if self._is_active(resp)]
        if not live:
            self._ignore(index, ev, "NO_ACTIVE_RESPONSE")
            return

        self.barge_ins.append({"event_id": event_id, "response_ids": list(live)})
        for rid in live:
            self._truncate_response(rid)

    def report(self):
        return {"context": self.items, "barge_ins": self.barge_ins,
                "cancelled_calls": sorted(self.cancelled),
                "ignored": self.ignored}


def evaluate_case(doc):
    name, audio, min_ms, context, events = load_case(doc)
    session = Session(audio, min_ms, context)
    for index, ev in enumerate(events):
        session.apply(index, ev)
    return {"name": name, "valid": True, "error": None, **session.report()}
