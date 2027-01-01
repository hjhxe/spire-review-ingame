"""Use the AIow observation taken inside the host, only for the verified room state."""
from collections import OrderedDict
import json

import aiow
import review
import room_replay
from reward_actions import DecisionFrame


class RoomReplay(room_replay.RoomReplay):
    """Share verified prefixes within this report, never branch draws or event probes."""
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.prefixes = OrderedDict()

    def _native(self, backend, file, actions, fork=-1, seed=0):
        self.check_cancelled()
        if fork != -1 or seed:
            return self._observe(backend, file, actions, fork, seed)
        start = file if isinstance(file, room_replay.ReplayStart) else room_replay.ReplayStart(file, ())
        key = (start.path, tuple(actions), json.dumps(
            (start.disabled_melted, start.counter_states, start.page_number), sort_keys=True))
        if key in self.prefixes:
            self.prefixes.move_to_end(key)
            return self.prefixes[key]
        frame = self._observe(backend, file, actions, fork, seed)
        if frame is not None and (actions or frame.kind != backend.schema.Kind.EVENT):
            self.prefixes[key] = frame
            if len(self.prefixes) > 128:
                self.prefixes.popitem(last=False)
        return frame

    def _observe(self, backend, file, actions, fork, seed):
        frame = super()._native(backend, file, actions, fork, seed)
        if frame is None or frame is room_replay.DEATH or frame.aiow.get("aiow") is not None:
            return frame
        s = backend.schema
        # The mod may immediately leave a completed room instead of evaluating
        # its empty menu. Keep that menu for the timeline and take only the
        # estimate at the resulting map. Never use the next room or its policy.
        forced = backend.forced_action(frame)
        if forced is None or frame.table(s.Table.ACTIONS)[forced, s.ActionCol.VERB] != s.Verb.PROCEED:
            return frame
        after = super()._native(backend, file, [*actions, forced], fork, seed)
        if (after is not None and after is not room_replay.DEATH and after.kind == s.Kind.MAP
                and after.gvals[s.G.TOTAL_FLOOR] == frame.gvals[s.G.TOTAL_FLOOR]
                and after.gvals[s.G.ACT_INDEX] == frame.gvals[s.G.ACT_INDEX]
                and getattr(after, "relic_digest", None)):
            prediction = after.aiow.get("aiow")
            if prediction and aiow.valid_probability(prediction.get("pwin")):
                frame.aiow = dict(aiow=dict(pwin=prediction["pwin"], action=None, actions=[]), advanced=True)
        return frame


class RoomModel(review.RecordingBackend):
    # Same public verification tables as the combat host. The AIow network
    # consumes only its own in-process capture, never these Advisor bytes.
    replay_flags = 134216475
    native_predictions = True
    engine = None

    def __init__(self, mod, adapter):
        super().__init__(mod)
        self.adapter = adapter
        self.model_hash = adapter.model_hash

    def with_prediction(self, frame, prediction):
        if not isinstance(frame, DecisionFrame):
            frame = DecisionFrame(frame, None, None)
        frame.aiow = prediction
        return frame

    def forced_action(self, frame):
        index = frame.aiow.get("aiowAuto")
        if type(index) is int and 0 <= index < frame.n_actions:
            s = self.schema
            verb = frame.table(s.Table.ACTIONS)[index, s.ActionCol.VERB]
            if verb in (s.Verb.PROCEED, s.Verb.CONFIRM_SELECTION, s.Verb.OPEN_CHEST):
                return index
        return None

    def read_prediction(self, frame):
        packet = frame.aiow
        reply = packet.get("aiow")
        if reply is None:
            return {"reason": packet.get("aiowError") or "重放程序未返回 AIow 的房间估值。"}
        if not isinstance(reply, dict) or not aiow.valid_probability(reply.get("pwin")):
            raise ValueError("AIow 未返回有效的房间估值。")
        if reply.get("action") is None and reply.get("actions") == []:
            return dict(model=self.adapter.name, model_hash=self.model_hash, pwin=reply["pwin"], actions=[])
        aiow.validate_reply(reply, frame.n_actions)
        actions = sorted(reply["actions"], key=lambda a: (a["row"] != reply["action"], -a["prob"]))
        return dict(reply, model=self.adapter.name, model_hash=self.model_hash, actions=actions)

    def room_prediction(self, frame, serial, kind, replay, folder, entries, logs):
        if frame.gvals[self.schema.G.IN_COMBAT]:
            # Combat estimates come from the checked, committed hand sequence.
            return {}
        observed = dict(serial=serial, kind=kind)
        location = replay._locate(self, frame, observed, folder, entries, logs)
        if location is not None:
            native = replay._native(self, *location)
            if native is not None and room_replay.exact_public_match(native, frame, self.schema):
                return self.read_prediction(native)
        return {"reason": "AIow 重放未能核对该局面。"}

    @staticmethod
    def route_scores(row, prediction, choices, chosen):
        # Only compare exits from the same map. Never use the actual landing
        # room or an action weight as an estimated chance of winning.
        values = {}
        for option in prediction.get("routes") or ():
            index = option.get("row") if isinstance(option, dict) else None
            if (type(index) is not int or index not in choices or index in values
                    or not aiow.valid_probability(option.get("pwin"))):
                values.clear()
                break
            values[index] = option["pwin"]
        if values.keys() != choices.keys():
            row["replay_status"] = prediction.get("routeError") or "AIow 未能核对全部可选路线。"
            return
        row["route_options"] = [
            dict(label=choices[i][1], win=values[i], played=i == chosen, ai=i == row.get("ai_action"))
            for i in sorted(values, key=values.get, reverse=True)
        ]
