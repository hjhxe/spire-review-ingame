"""Paired Advisor requests must agree on the whole branch, not only the current hand."""
import base64
import hashlib
import json
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "SpireReviewInGame/bridge"))
import combat_inference
import review


def frame(step, clock=0, body=b"hand"):
    return bytes([step]) * 4 + clock.to_bytes(4, "little") + body


def step(turn, index, action=1, body=b"hand"):
    return dict(turn=turn, action=action, step=index,
                frame=base64.b64encode(frame(index, 17, body)).decode())


def ask(engine, index, previous, request=1, *, clock=0, body=b"hand", peek=False):
    return engine.infer(req_id=request, game="branch", frame_bytes=frame(index, clock, body),
                        prev_action=previous, peek=peek)


class ReplyTests(unittest.TestCase):
    def setUp(self):
        schema = SimpleNamespace(H=SimpleNamespace(STEP_ID=0, HOST_US=1),
                                 G=SimpleNamespace(IN_COMBAT=0, TOTAL_FLOOR=1, COMBAT_ROUND=2))
        proto = SimpleNamespace(parse_frame=lambda raw: SimpleNamespace(n_actions=2, raw=raw, payload=raw,
                                                                         gvals=(1, 6, 1)))
        self.enterContext(patch.dict(sys.modules, {"spire": SimpleNamespace(schema=schema), "spire.proto": proto}))
        self.observe = self.enterContext(patch.object(combat_inference.decision_results, "observe", return_value=True))
        self.reply = dict(ok=True, model="silent", reset_flags=42, character_mismatch=False,
                          trackers_reset=False, n_actions=2, pwin=.9,
                          actions=[dict(row=1, prob=.8, banned=False), dict(row=0, prob=.2, banned=False)])
        self.engine = SimpleNamespace(model=SimpleNamespace(reset_flags=42),
                                      infer=Mock(return_value=self.reply))
        self.steps = [step(1, 0), step(1, 1), step(2, 2)]
        self.replies = combat_inference.Replies("takeover", "silent", 10000)

    def record(self):
        ai = self.replies.takeover(self.engine)
        for i, prev in enumerate((-1, 1, 1)):
            ask(ai, i, prev, i + 1)
        self.engine.infer.reset_mock()

    def test_whole_fight_first_rebases_ids_and_observes_current_frames(self):
        self.record()
        turn = self.replies.turns(self.engine, self.steps)
        hit = ask(turn(2), 2, 1, clock=38)
        self.assertEqual(hit, dict(self.reply, id=1))
        self.assertEqual(self.observe.call_args.args[2].raw, frame(2, 38))
        hit["actions"].clear()
        self.assertEqual(ask(turn(2), 2, 1, 77, clock=41), dict(self.reply, id=77))
        self.engine.infer.assert_not_called()

    def test_turns_first_and_divergence_inside_whole_fight(self):
        replies = combat_inference.Replies("diff", "silent", 10000)
        turn = replies.turns(self.engine, self.steps)
        first = turn(1)
        ask(first, 0, -1)
        ask(first, 1, 1)
        ask(turn(2), 2, 1)
        self.engine.infer.reset_mock()
        ai = replies.takeover(self.engine)
        for i, prev in enumerate((-1, 1, 1)):
            self.assertEqual(ask(ai, i, prev, i + 1)["id"], i + 1)
        self.assertEqual(self.observe.call_count, 3)
        self.engine.infer.assert_not_called()
        other = replies.takeover(self.engine)
        ask(other, 0, -1)
        ask(other, 1, 1, body=b"different")
        ask(other, 2, 1)
        self.assertEqual(self.engine.infer.call_count, 2)
        self.assertEqual(self.observe.call_count, 4)

    def test_same_hand_does_not_erase_different_history_or_missing_steps(self):
        self.record()
        for steps in ([step(1, 0, 0), *self.steps[1:]], [step(1, 0, body=b"other"), *self.steps[1:]],
                      self.steps[1:], [dict(self.steps[0], frame="!"), *self.steps[1:]], []):
            self.assertIs(ask(self.replies.turns(self.engine, steps)(2), 2, 1), self.reply)
        turn = self.replies.turns(self.engine, self.steps)
        self.assertIs(ask(turn(2), 2, 0), self.reply)
        self.assertIs(ask(turn(2), 3, 1), self.reply)
        self.assertIs(ask(turn(2), 2, 1, peek=True), self.reply)
        self.observe.assert_not_called()
        self.assertEqual(self.engine.infer.call_count, 8)

    def test_refused_tracker_update_falls_back_for_rest_of_branch(self):
        self.record()
        self.observe.return_value = False
        turn = self.replies.turns(self.engine, self.steps)(1)
        ask(turn, 0, -1)
        ask(turn, 1, 1)
        self.observe.assert_called_once()
        self.assertEqual(self.engine.infer.call_count, 2)

    def test_invalid_replies_and_overflow_are_not_retained(self):
        for change in (dict(ok=False), dict(model="other"), dict(reset_flags=7), dict(trackers_reset=True),
                       dict(character_mismatch=True), dict(pwin=float("nan")), dict(actions=[]),
                       dict(n_actions=3), dict(actions=[self.reply["actions"][0]] * 2)):
            self.engine.infer.return_value = dict(self.reply, **change)
            ask(self.replies.takeover(self.engine), 0, -1)
        self.engine.infer.return_value = self.reply
        self.replies.limit = 1
        ask(self.replies.takeover(self.engine), 0, -1)
        self.assertEqual(self.replies.entries, {})
        self.assertEqual(self.replies.size, 0)

    def recording(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.object(review, "OUTPUT", root))
        checkpoint = root / "silent.pt"
        checkpoint.write_bytes(b"weights")
        self.engine.model.ckpt_path = checkpoint
        self.engine.model.tok = SimpleNamespace(config=SimpleNamespace(public_history=False))
        self.engine.ux_guard_enabled = True
        self.digest = combat_inference.decision_results.weight_hash(checkpoint)
        self.path = root / "decision-results/main.jsonl"
        self.path.parent.mkdir()
        self.attempt = dict(floor=6, begin=dict(session="main", serial=8), end=dict(session="main", serial=10),
                            _frame_entries={"main": []})
        self.rows = []
        self.steps = [step(1, 0), step(1, 1, body=b"new")]
        for serial, hand in ((9, b"hand"), (10, b"new")):
            raw = frame(serial, 123, hand)
            path = root / f"{serial}.bin"
            path.write_bytes(raw)
            self.attempt["_frame_entries"]["main"].append((path, serial, "COMBAT", False))
            result = dict(self.reply, model_file=checkpoint.name, id=serial, ux_guard_enabled=True, pwin=.75)
            self.rows.append(dict(schema=1, session="main", serial=serial, peek=False, result=result,
                                  weights=self.digest.upper(), sha=hashlib.sha256(raw).hexdigest().upper()))

    def start(self, **changes):
        self.path.write_text("".join(json.dumps(r) + "\n" for r in self.rows), encoding="utf8")
        self.replies = combat_inference.Replies("takeover", "silent", 10000)
        return self.replies.takeover(self.engine, attempt=dict(self.attempt, **changes),
                                     steps=self.steps, model_hash=self.digest)

    def test_live_result_advances_replayed_state_and_can_feed_turns(self):
        self.recording()
        ai = self.start()
        hit = ask(ai, 0, -1, request=44, clock=40)
        self.assertEqual((hit["id"], hit["pwin"]), (44, .75))
        self.assertEqual(self.observe.call_args.args[2].raw, frame(0, 40))
        self.assertEqual(ask(ai, 1, 1, body=b"new")["pwin"], .75)
        turn = self.replies.turns(self.engine, self.steps)(1)
        self.assertEqual(ask(turn, 0, -1)["pwin"], .75)
        self.engine.infer.assert_not_called()
        self.assertEqual(self.observe.call_count, 3)

    def test_live_cannot_rejoin_after_different_action_or_observation(self):
        self.recording()
        ai = self.start()
        self.assertEqual(ask(ai, 0, -1)["pwin"], .75)
        self.assertIs(ask(ai, 1, 0, body=b"new"), self.reply)
        ai = self.start()
        self.assertIs(ask(ai, 0, -1, body=b"other"), self.reply)
        self.assertIs(ask(ai, 1, 1, body=b"new"), self.reply)
        self.observe.assert_called_once()

    def test_unverified_live_context_and_missing_or_duplicate_frames_fall_back(self):
        self.recording()
        entries = self.attempt["_frame_entries"]["main"]
        for change in (dict(end=dict(session="reload", serial=10)), dict(floor=7),
                       dict(begin=dict(session="main", serial=9)), dict(_frame_entries={}),
                       dict(_frame_entries={"main": [entries[0], entries[0]]}),
                       dict(_frame_entries={"main": [(*entries[0][:3], True)]})):
            self.assertIs(ask(self.start(**change), 0, -1), self.reply)
        self.engine.model.tok.config.public_history = True
        self.assertIs(ask(self.start(), 0, -1), self.reply)
        self.engine.model.tok.config.public_history = False
        entries[0][0].unlink()
        self.assertIs(ask(self.start(), 0, -1), self.reply)
        self.observe.assert_not_called()

    def test_live_reply_requires_exact_weights_and_unmodified_policy(self):
        self.recording()
        original = self.rows[0]
        for change in (dict(sha="other"), dict(peek=True), dict(weights="other"),
                       *(dict(result=dict(original["result"], **delta)) for delta in
                         [dict(trackers_reset=True), dict(ux_guard_enabled=False), dict(ux_guard_event="override"),
                          dict(reset_flags=0), dict(character_mismatch=True), dict(auto_switch_error="failed")])):
            self.rows[0] = dict(original, **change)
            self.assertIs(ask(self.start(), 0, -1), self.reply)
        self.rows[0] = original
        self.digest = "different"
        self.assertIs(ask(self.start(), 0, -1), self.reply)
        self.observe.assert_not_called()

    def test_live_observe_refusal_still_runs_inference(self):
        self.recording()
        self.observe.return_value = False
        self.assertIs(ask(self.start(), 0, -1), self.reply)
        self.observe.assert_called_once()
        self.engine.infer.assert_called_once()


if __name__ == "__main__":
    unittest.main()
