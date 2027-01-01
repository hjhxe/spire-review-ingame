"""The opening map is recorded before the new act's first room save."""
from copy import copy
import hashlib
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace as NS
import unittest
from unittest.mock import Mock, patch

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "SpireReviewInGame/bridge"))
import aiow_rooms
import review
from run_journal import Journal

sys.path.insert(0, str(review.search_game() / "server"))
from spire import schema as s


def screen(kind, state, act, room):
    empty = np.zeros((0, 0), dtype="<i4")
    actions = np.zeros((2, s.N_COLS[s.Table.ACTIONS]), dtype="<i4")
    actions[:, s.ActionCol.VERB] = (s.Verb.DISCARD_POTION,
                                    s.Verb.TRAVEL if kind == s.Kind.MAP else s.Verb.PROCEED)
    return NS(kind=kind, vocab_hash=1, catalog_hash=2, relic_digest="R", directory=[],
              gvals={s.G.ACT_INDEX: act, s.G.ACT_FLOOR: room, s.G.TOTAL_FLOOR: 29,
                     s.G.IN_COMBAT: 0, s.G.N_SEATS: 1},
              payload=bytes(s.GLOBAL_OFFSET) + bytes([state]) + bytes(32), n_actions=len(actions),
              table=lambda k: actions if k == s.Table.ACTIONS else empty)


class ActMapTests(unittest.TestCase):
    def setUp(self):
        folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.file = folder / "act-02-room-14-finished-room-A.save"
        self.file.write_bytes(b"boss")
        self.later = folder / "act-03-room-01-entry-B.save"
        self.later.write_bytes(b"after travel")
        self.reward = screen(s.Kind.REWARD, 1, 1, 14)
        self.overlay = screen(s.Kind.REWARD, 2, 1, 15)
        self.target = screen(s.Kind.MAP, 3, 2, 0)
        self.trace = [(10, self.reward, 1), (11, self.overlay, -1), (12, self.target, 1)]
        events = []

        def add(event, act, **data):
            events.append(dict(schema=1, stream="a", seq=len(events) + 1, type=event, act=act, floor=29, **data))

        add("start", 1)
        add("save", 1, through=1, checkpoint=hashlib.sha256(self.file.read_bytes()).hexdigest())
        for serial, frame, _ in self.trace:
            add("frame", frame.gvals[s.G.ACT_INDEX], kind=frame.kind.name, session="run", serial=serial,
                sha=hashlib.sha256(frame.payload).hexdigest(), peek=frame.kind == s.Kind.MAP)
        add("action", 2, id=1, capturedThrough=5, session="run", serial=12, kind="MAP", verb="TRAVEL", data={})
        add("save", 2, through=6, checkpoint=hashlib.sha256(self.later.read_bytes()).hexdigest())
        self.plan = Journal(events, folder)
        self.host = aiow_rooms.RoomReplay({})
        self.addCleanup(self.host.close)
        self.host.checkpoints[2, 14] = [self.file]
        self.host.checkpoints[3, 1] = [self.later]
        self.host.ledger = NS(journal=self.plan)
        self.host._trace = Mock(return_value=self.trace)
        self.backend = NS(schema=s, native_predictions=True, vocab=lambda: None,
                          read_prediction=lambda frame: frame.aiow)
        self.reached = copy(self.target)
        self.reached.aiow = {"pwin": .75}
        self.host._native = Mock(side_effect=lambda backend, file, actions:
                                 {(): self.reward, (1,): self.reached}.get(tuple(actions)))

    def locate(self, kind="MAP"):
        return self.host._locate(self.backend, self.target, dict(serial=12, kind=kind), Path("run"), (), {})

    def test_travel_peek_uses_boss_rewards_not_later_save_or_closing_overlay(self):
        predict = aiow_rooms.RoomModel.room_prediction
        self.assertEqual(predict(self.backend, self.target, 12, "MAP", self.host, Path("run"), (), {}),
                         {"pwin": .75})
        self.assertEqual([c.args[1:] for c in self.host._native.call_args_list],
                         [(self.file, []), (self.file, [1]), (self.file, [1])])
        self.assertIsNone(self.host._locate(self.backend, self.overlay, dict(serial=11, kind="REWARD"),
                                            Path("run"), (), {}))

    def test_requires_matching_replay_including_relics_and_vocabulary(self):
        for change in (dict(relic_digest="wrong"), dict(vocab_hash=3), dict(payload=self.target.payload + b"x")):
            with self.subTest(change=change), patch.dict(vars(self.reached), change):
                self.assertIsNone(self.locate())
        self.trace[0] = (10, self.reward, 0)
        self.assertIsNone(self.locate())

    def test_missing_or_untrusted_checkpoint_never_falls_forward_to_next_room(self):
        self.file.write_bytes(b"other branch")
        self.assertIsNone(self.locate())
        self.file.unlink()
        self.assertIsNone(self.locate())
        self.host._native.assert_not_called()

    def test_requires_intact_same_floor_and_stream(self):
        for serial in (10, 11, 12):
            for change in (dict(stream="b"), dict(act=0), dict(floor=30)):
                with self.subTest(serial=serial, change=change), patch.dict(self.plan.frames["run", serial], change):
                    self.assertIsNone(self.locate())
        self.plan.unsafe.add(("a", 29))
        self.assertIsNone(self.locate())
        self.plan.unsafe.clear()
        self.plan.conflicts.add(("run", 10))
        self.assertIsNone(self.locate())
        self.host._native.assert_not_called()

    def test_only_aiow_opening_maps_with_recorded_rewards_are_eligible(self):
        with patch.object(self.backend, "native_predictions", False):
            self.assertIsNone(self.locate())
        with patch.dict(self.target.gvals, {s.G.ACT_FLOOR: 1}):
            self.assertIsNone(self.locate())
        self.assertIsNone(self.locate("REWARD"))
        with patch.object(self.target, "kind", s.Kind.REWARD):
            self.assertIsNone(self.locate())
        with patch.object(self.host._trace, "return_value", self.trace[-1:]):
            self.assertIsNone(self.locate())
        self.host._native.assert_not_called()


if __name__ == "__main__":
    unittest.main()
