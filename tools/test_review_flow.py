"""Regression checks for room navigation; uses the installed Advisor schema, no model."""
from pathlib import Path
from types import SimpleNamespace
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "SpireReviewInGame/bridge"))
import review

mod = review.search_game()
if mod is None:
    raise RuntimeError("Install SpireAdvisor before running these checks.")
sys.path.insert(0, str(mod / "server"))
from spire import schema as s


def frame(kind, *, floor=15, step=1, payload=b"same reward", verb=s.Verb.PROCEED):
    return SimpleNamespace(
        kind=kind, episode_id=1, step_id=step, vocab_hash=1,
        gvals={s.G.TOTAL_FLOOR: floor, s.G.N_SEATS: 1, s.G.IN_COMBAT: 0},
        payload=bytes(s.GLOBAL_OFFSET) + payload, n_actions=1,
        table=lambda _: {(0, s.ActionCol.VERB): verb},
    )


class RoomFlowTests(unittest.TestCase):
    def test_map_visit_returns_to_unchanged_rewards(self):
        trace = [(1, frame(s.Kind.REWARD), 0), (2, frame(s.Kind.MAP), -1),
                 (3, frame(s.Kind.REWARD), 0)]
        self.assertEqual(review.reward_return_visits(trace, s), {2})

    def test_recorded_travel_is_not_a_map_preview(self):
        trace = [(1, frame(s.Kind.REWARD), 0), (2, frame(s.Kind.MAP, verb=s.Verb.TRAVEL), 0),
                 (3, frame(s.Kind.REWARD), 0)]
        self.assertEqual(review.reward_return_visits(trace, s), set())

    def test_changed_rewards_are_not_skipped(self):
        trace = [(1, frame(s.Kind.REWARD), 0), (2, frame(s.Kind.MAP), -1),
                 (3, frame(s.Kind.REWARD, payload=b"reward claimed"), 0)]
        self.assertEqual(review.reward_return_visits(trace, s), set())

    def test_card_preview_still_returns_to_rewards(self):
        trace = [(1, frame(s.Kind.REWARD), 0),
                 (2, frame(s.Kind.CARD_REWARD, verb=s.Verb.SKIP), 0),
                 (3, frame(s.Kind.REWARD), 0)]
        self.assertEqual(review.reward_return_visits(trace, s), {2})

    def test_purchase_waits_for_card_selection_and_confirmation(self):
        backend = SimpleNamespace(schema=s)
        before = frame(s.Kind.SHOP)
        for kind in (s.Kind.CARD_SELECT, s.Kind.CONFIRM):
            with self.subTest(kind=kind):
                self.assertTrue(review.branch_waits(before, 0, frame(kind, step=2), backend))
        self.assertFalse(review.branch_waits(before, 0, frame(s.Kind.SHOP, step=4), backend))

    def test_purchase_never_waits_across_rooms(self):
        backend = SimpleNamespace(schema=s)
        self.assertFalse(review.branch_waits(frame(s.Kind.SHOP), 0,
                                             frame(s.Kind.CARD_SELECT, floor=16, step=2), backend))


if __name__ == "__main__":
    unittest.main()
