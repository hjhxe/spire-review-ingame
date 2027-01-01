"""A return to the same reward list must retain the actual card visits."""
from copy import copy
from pathlib import Path
import sys
from types import SimpleNamespace as NS
import unittest
from unittest.mock import Mock

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "SpireReviewInGame/bridge"))
import review
import room_replay

sys.path.insert(0, str(review.search_game() / "server"))
from spire import schema as s


def screen(kind, state):
    actions = np.zeros((3, s.N_COLS[s.Table.ACTIONS]), dtype="<i4")
    actions[:, s.ActionCol.VERB] = s.Verb.CHOOSE_OPTION, s.Verb.CHOOSE_OPTION, s.Verb.PROCEED
    if kind == s.Kind.CARD_REWARD:
        actions[0, s.ActionCol.VERB] = s.Verb.SKIP
    empty = np.zeros((0, 0), dtype="<i4")
    return NS(kind=kind, vocab_hash=1, catalog_hash=2, relic_digest="checked", directory=[],
              gvals={s.G.ACT_INDEX: 0, s.G.ACT_FLOOR: 7, s.G.TOTAL_FLOOR: 7,
                     s.G.IN_COMBAT: 0, s.G.N_SEATS: 1},
              payload=bytes(s.GLOBAL_OFFSET) + bytes([state]) + bytes(32), n_actions=len(actions),
              table=lambda k: actions if k == s.Table.ACTIONS else empty)


class RewardTraceTests(unittest.TestCase):
    def setUp(self):
        self.host = room_replay.RoomReplay({})
        self.addCleanup(self.host.close)
        self.backend = NS(schema=s, vocab=lambda: None)
        self.file = Path("act-01-room-07-finished-room-A.save")
        self.host.checkpoints[1, 7] = [self.file]
        self.folder = Path("session")
        self.reward = screen(s.Kind.REWARD, 1)
        self.card = screen(s.Kind.CARD_REWARD, 2)
        self.back = copy(self.reward)
        # The restored serial is not a timestamp. Only recording order matters.
        self.trace = [(30, self.reward, 1), (42, self.card, 0), (8, self.back, 2)]
        self.states = {(): self.reward, (1,): self.card, (1, 0): self.back}
        self.host._native = Mock(side_effect=lambda backend, file, path: self.states.get(tuple(path)))
        self.host._trace = Mock(side_effect=lambda *args: self.trace)

    def locate(self, index=-1):
        serial, target, _ = self.trace[index]
        kind = "CARDREWARD" if target.kind == s.Kind.CARD_REWARD else target.kind.name
        return self.host._locate(self.backend, target, dict(serial=serial, kind=kind), self.folder, (), {})

    def test_distinct_visits_and_concrete_offer_for_both_backends(self):
        for native in (False, True):
            self.backend.native_predictions = native
            self.assertEqual(self.locate(0), (self.file, []))
            self.assertEqual(self.locate(1), (self.file, [1]))
            self.assertEqual(self.locate(), (self.file, [1, 0]))

    def test_collect_gold_before_looking_and_claim_another_reward_afterwards(self):
        gold, taken = screen(s.Kind.REWARD, 3), screen(s.Kind.REWARD, 4)
        self.states = {(): gold, (0,): self.reward, (0, 1): self.card, (0, 1, 0): self.back,
                       (0, 1, 0, 0): taken}
        self.trace = [(20, gold, 0), *self.trace[:2], (8, self.back, 0), (9, taken, 2)]
        self.assertEqual(self.locate(-2), (self.file, [0, 1, 0]))
        self.assertEqual(self.locate(), (self.file, [0, 1, 0, 0]))
        self.states[(0,)] = taken
        self.assertIsNone(self.locate())

    def test_skipping_taking_and_skipping_preserves_the_entire_history(self):
        other = screen(s.Kind.CARD_REWARD, 5)
        taken = screen(s.Kind.REWARD, 7)
        self.trace = [*self.trace[:2], (8, self.back, 0), (9, other, 1), (10, taken, 1),
                      (11, self.card, 0), (12, taken, 2)]
        self.states.update({(1, 0, 0): other, (1, 0, 0, 1): taken, (1, 0, 0, 1, 1): self.card,
                            (1, 0, 0, 1, 1, 0): taken})
        self.assertEqual(self.locate(), (self.file, [1, 0, 0, 1, 1, 0]))

    def test_reopen_same_cards_then_a_second_offer(self):
        second = screen(s.Kind.CARD_REWARD, 4)
        self.trace = [*self.trace[:2], (8, self.back, 1), (43, self.card, 0), (44, self.back, 0),
                      (45, second, 0), (46, self.back, 2)]
        self.states.update({(1, 0, 1): self.card, (1, 0, 1, 0): self.back,
                            (1, 0, 1, 0, 0): second, (1, 0, 1, 0, 0, 0): self.back})
        self.assertEqual(self.locate(3), (self.file, [1, 0, 1]))
        self.assertEqual(self.locate(), (self.file, [1, 0, 1, 0, 0, 0]))

    def test_follow_up_begins_after_parent_and_still_plays_the_return(self):
        self.trace.insert(0, (12, screen(s.Kind.EVENT, 9), 0))
        self.states = {(0, *key): value for key, value in self.states.items()}
        prefix = [0]
        actual = self.host._reach_recorded_result(self.backend, self.file, prefix, self.back, self.folder,
                                                   (), {}, dict(floor=7, serial=12), 8)
        self.assertIs(actual, self.back)
        self.assertEqual(prefix, [0, 1, 0])

    def test_opening_card_is_not_the_reopened_card(self):
        self.trace = [self.trace[1], (8, self.back, 1), (43, self.card, 0)]
        self.states = {(): self.card, (0,): self.back, (0, 1): self.card}
        self.assertEqual(self.locate(), (self.file, [0, 1]))

    def test_uncommitted_map_view_does_not_consume_a_reward_action(self):
        self.trace = [(9, self.reward, 2), (14, screen(s.Kind.MAP, 9), -1), *self.trace]
        self.assertEqual(self.locate(2), (self.file, []))
        self.assertEqual(self.locate(), (self.file, [1, 0]))

    def test_never_guess_an_open_or_skip(self):
        for index in (0, 1):
            original = self.trace[index]
            for invalid in (-1, 3):
                self.trace[index] = (*original[:2], invalid)
                self.assertIsNone(self.locate())
            self.trace[index] = original

    def test_wrong_offer_relic_or_result_cannot_fall_back_to_first_visit(self):
        wrong = copy(self.card)
        wrong.relic_digest = "changed"
        for path, value in [((1,), screen(s.Kind.CARD_REWARD, 5)), ((1,), wrong),
                            ((1, 0), None), ((1, 0), screen(s.Kind.REWARD, 6))]:
            original = self.states[path]
            self.states[path] = value
            self.assertIsNone(self.locate())
            self.states[path] = original


if __name__ == "__main__":
    unittest.main()
