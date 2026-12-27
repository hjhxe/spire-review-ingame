"""Reuse verified Advisor replies during simulations of a single fight."""
import base64
import hashlib
import json
import struct

import decision_results


def _extend(prefix, previous, raw):
    from spire import schema

    # Keep even the episode and step IDs. Only the cost of encoding the frame can vary.
    clock = int(schema.H.HOST_US) * 4
    if len(raw) < clock + 4 or type(previous) is not int or not -1 <= previous < 2**31:
        return None
    key = hashlib.sha256(prefix)
    key.update(struct.pack("<i", previous))
    key.update(raw[:clock])
    key.update(memoryview(raw)[clock + 4:])
    return key.digest()


def _live_key(raw, schema):
    # The two producers number decisions independently. Preserve the episode,
    # automatic steps, full observation and action table. Never rebase the
    # step ID when comparing two *simulations* in _extend.
    step, clock = int(schema.H.STEP_ID) * 4, int(schema.H.HOST_US) * 4
    if not 0 <= step < clock or len(raw) < clock + 4:
        raise ValueError("Incomplete Advisor header")
    return hashlib.sha256(raw[:step] + raw[step + 4:clock] + raw[clock + 4:]).digest()


def _live_replies(engine, attempt, steps, model_hash):
    """Index live observations by the verified player's complete replay prefix."""
    begin, end = attempt.get("begin") or {}, attempt.get("end") or {}
    session = begin.get("session")
    first, last = begin.get("serial"), end.get("serial")
    entries = attempt.get("_frame_entries", {}).get(session)
    if (not entries or not session or session != end.get("session")
            or type(first) is not int or type(last) is not int or first >= last):
        return {}
    # Recorded replies do not contain a snapshot of PublicHistory. For a
    # model that consumes it the current observation cannot establish equality.
    model = engine.model
    if getattr(model.tok.config, "public_history", None) is not False:
        return {}

    import review
    from spire import schema
    from spire.proto import parse_frame

    checkpoint = model.ckpt_path
    candidates, matched = {}, {}
    try:
        if decision_results.weight_hash(checkpoint) != model_hash:
            return {}
        for path, serial, _, peek in entries:
            if peek or not first < serial <= last:
                continue
            raw = path.read_bytes()
            key = _live_key(raw, schema)
            candidates[key] = (serial, raw) if key not in candidates else None
    except (OSError, ValueError):
        return {}

    results = decision_results.Results(review.OUTPUT)
    prefix, previous = b"", -1
    for index, step in enumerate(steps):
        if step.get("step") != index or type(step.get("action")) is not int or step["action"] < 0:
            break
        try:
            raw = base64.b64decode(step["frame"], validate=True)
            prefix = _extend(prefix, previous, raw)
            if prefix is None:
                break
            previous = step["action"]
            source = candidates.pop(_live_key(raw, schema), None)
            if source is None:
                continue
            serial, recorded = source
            frame = parse_frame(recorded)
            if (not frame.gvals[schema.G.IN_COMBAT] or frame.gvals[schema.G.TOTAL_FLOOR] != attempt["floor"]
                    or frame.gvals[schema.G.COMBAT_ROUND] != step["turn"] or previous >= frame.n_actions):
                break
            result = results.lookup(session, serial, frame, False, checkpoint)
        except (KeyError, OSError, ValueError, TypeError, OverflowError):
            break
        if (result and result.get("trackers_reset") is False and result.get("character_mismatch") is False
                and result.get("ux_guard_enabled") is engine.ux_guard_enabled and not result.get("ux_guard_event")
                and result.get("reset_flags") == int(model.reset_flags) and not result.get("auto_switch_error")
                and result["actions"] and not result["actions"][0]["banned"]):
            matched[prefix] = result
    return matched


def _turn_starts(steps):
    """History just before each real turn. The first request supplies its own previous action."""
    starts = {}
    prefix, previous, turn = b"", -1, 0
    for index, step in enumerate(steps):
        number, action = step.get("turn"), step.get("action")
        if (step.get("step") != index or type(number) is not int or number < max(turn, 1)
                or type(action) is not int or action < 0 or not step.get("frame")):
            break
        try:
            raw = base64.b64decode(step["frame"], validate=True)
        except (TypeError, ValueError):
            break
        following = _extend(prefix, previous, raw)
        if following is None:
            break
        if number != turn:
            starts[number] = prefix
        turn, previous, prefix = number, action, following
    return starts


class Replies:
    """One writer, then one reader in the other mode. Never persisted to disk."""

    def __init__(self, mode, model, limit):
        self.mode = mode
        self.model = model
        self.limit = limit
        self.size = 0
        self.entries = {}

    def record(self, key, result, engine):
        actions = result.get("actions")
        q = result.get("pwin")
        if (result.get("ok") is not True or result.get("model") != self.model
                or result.get("character_mismatch") is not False or result.get("trackers_reset") is not False
                or result.get("reset_flags") != int(engine.model.reset_flags)
                or type(q) not in (int, float) or not 0 <= q <= 1
                or not isinstance(actions, list) or not actions or len(actions) != result.get("n_actions")
                or not all(isinstance(a, dict) and type(a.get("row")) is int and type(a.get("banned")) is bool
                           and type(a.get("prob")) in (int, float) and 0 <= a["prob"] <= 1 for a in actions)
                or {a["row"] for a in actions} != set(range(len(actions)))
                or key in self.entries):
            return False
        try:
            data = json.dumps(result, separators=(",", ":"), allow_nan=False).encode()
        except (ValueError, TypeError):
            return False
        size = len(key) + len(data)
        if self.size + size > self.limit:
            return False
        self.entries[key] = data
        self.size += size
        return True

    def takeover(self, engine, *, attempt=None, steps=(), model_hash=None):
        writing = self.mode == "takeover"
        branch = _Branch(engine, self, b"", writing)
        if writing and attempt and steps and model_hash:
            branch.live = _live_replies(engine, attempt, steps, model_hash)
        return branch

    def turns(self, engine, steps):
        starts = _turn_starts(steps)
        return lambda turn: (_Branch(engine, self, starts[turn], self.mode == "diff")
                             if turn in starts else engine)


class _Branch:
    """The host still plays every step. Only the neural forward pass may be skipped."""

    def __init__(self, engine, replies, prefix, writing):
        self.engine = engine
        self.replies = replies
        self.prefix = prefix
        self.writing = writing
        self.live = {}

    def __getattr__(self, name):
        return getattr(self.engine, name)

    def infer(self, *, req_id, game, frame_bytes, prev_action, peek):
        def infer():
            return self.engine.infer(req_id=req_id, game=game, frame_bytes=frame_bytes,
                                     prev_action=prev_action, peek=peek)

        if peek or self.prefix is None:
            return infer()
        key = _extend(self.prefix, prev_action, frame_bytes)
        self.prefix = None  # Never rejoin a branch after a mismatch or an unusable response.
        if key is None:
            return infer()
        if self.writing:
            result = self.live.pop(key, None)
            if result is not None:
                result = self._reuse(result, req_id, game, frame_bytes, prev_action)
            if result is None:
                result = infer()
            if self.replies.record(key, result, self.engine):
                self.prefix = key
            return result

        data = self.replies.entries.get(key)
        if data is not None:
            result = self._reuse(json.loads(data), req_id, game, frame_bytes, prev_action)
            if result is not None:
                self.prefix = key
                return result
        return infer()

    def _reuse(self, result, req_id, game, frame_bytes, prev_action):
        from spire import schema
        from spire.proto import parse_frame

        result = dict(result, id=req_id)
        frame = parse_frame(frame_bytes)
        # Advance this branch's trackers on the replay frame, even when a
        # live result supplied the action. Later requests may diverge.
        if (frame.n_actions == result["n_actions"]
                and decision_results.observe(self.engine, game, frame, prev_action, False, result, schema)):
            return result
        return None
