"""An AIow report owns its hands, reward boundary, and both combat comparisons."""
from pathlib import Path
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "SpireReviewInGame/bridge"))
import aiow_report_combat
import bridge
import progressive
import review

if __package__:
    from .verify_combat_coverage import verify_coverage
else:
    from verify_combat_coverage import verify_coverage


class ReportCombatTests(unittest.TestCase):
    def setUp(self):
        self.engine = SimpleNamespace(name="AIow", model_hash="a" * 64)
        self.actions = [dict(seq=i, floor=2, round=1, session="s", serial=3, verb="end_turn", attempt="final")
                        for i in (1, 2)]
        self.attempt = dict(floor=2, act=0, attempt="final", actions=self.actions,
                            begin=dict(session="s", serial=1), end=dict(session="s", serial=3, hp=50, won=True))
        self.ledger = {2: [self.attempt]}
        self.source = dict(id="s:3", session="s", serial=3, step=7, floor=2, act=1, round=1, won=0,
                           combat=True, kind="COMBAT", chosen="结束回合", decision_verb="END_TURN",
                           hp=55, max_hp=70, automatic=False, model="Net", model_hash="b" * 64,
                           predicted_hp=60, pwin=.88, top=[dict(label="Net")])
        self.reward = dict(id="s:4", session="s", serial=4, floor=2, won=1, combat=False,
                           kind="REWARD", hp=50, pwin=None, model="", top=[], chosen="", automatic=False,
                           act=1, round=0, step=8)
        self.rows = [self.source, self.reward]
        self.hands = [dict(seq=i + 1, step=i, turn=1, substep=0, action=0, phase="action", pwin=i * .2,
                           before=dict(hp=55, max_hp=70, context=dict(energy=2)), inventory=dict(relics=[]),
                           top=[dict(label="实选", played=True, ai=True, prob=1)]) for i in range(2)]
        self.post = dict(player=.67, ai=.79, attempt="final", victory=False)
        self.errors = []
        self.session = Mock(resources=("run", None, self.engine.model_hash))
        self.inputs = (({}, None, None, self.ledger), self.engine.name)
        self.session._inputs.return_value = self.inputs
        self.session.analyze.side_effect = self.result
        self.enterContext(patch.object(bridge, "CombatSession", return_value=self.session))

    def result(self, floor, start, progress, *, inputs, on_player=None):
        self.assertIs(inputs, self.inputs)
        return dict(ok=True, engine="aiow", model="AIow", modelHash=self.engine.model_hash,
                    floor=floor, mode="takeover" if start else "diff", fromTurn=start, maxTurns=0,
                    attempt="final", playerWon=True, playerFinalHp=50, postCombat=self.post,
                    playerSteps=self.hands)

    def complete(self, check=lambda: None):
        return aiow_report_combat.complete(
            Path("run"), self.rows, self.errors, None, lambda _: None, check=check,
            ledger=self.ledger, journal=None, desktop=False, engine=self.engine)

    def test_shared_observation_and_two_modes_produce_one_set_of_hands(self):
        first, second, reward = self.complete()
        self.assertEqual(self.errors, [])
        self.session._inputs.assert_called_once()
        self.session.close.assert_called_once()
        self.assertEqual([c.args[:2] for c in self.session.analyze.call_args_list], [(2, 1), (2, 0)])
        self.assertEqual((first["id"], second["id"]), ("s:3", "s:3/action/2"))
        self.assertEqual((first["combat_seq"], second["combat_seq"]), (1, 2))
        self.assertEqual((first["pwin"], second["pwin"], reward["pwin"]), (0, .2, .67))
        self.assertEqual(first["context"]["energy"], 2)
        self.assertEqual(first["context"]["inventory"]["relics"], [])
        for row in (first, second, reward):
            self.assertEqual((row["model"], row["model_hash"]), ("AIow", self.engine.model_hash))
        self.assertEqual(self.source["model"], "Net")
        self.assertIsNone(self.reward["pwin"])

    def test_picker_keeps_first_value_and_last_hand_without_duplicating_confirmation(self):
        self.actions[:] = [dict(self.actions[0], verb="choice_result", data=dict(indexes=[0, 1]))]
        for j, hand in enumerate(self.hands):
            hand.update(seq=1, substep=j, action=j, phase="pick")
        self.source.update(kind="CARDSELECT", _picker=(1,), _selected_count=2)
        self.rows[:0] = [dict(self.source, id=f"s:{j + 1}", serial=j + 1, _selected_count=j, _chosen_index=j,
                              chosen="选牌", decision_verb="SELECT_CARD") for j in range(2)]
        self.attempt["begin"]["serial"] = 0
        pick, committed, _ = self.complete()
        self.assertEqual(self.errors, [])
        self.assertEqual((pick["id"], committed["id"]), ("s:1", "s:3"))
        self.assertNotIn("combat_seq", pick)
        self.assertEqual((pick["pwin"], committed["choice_before_pwin"], committed["pwin"]), (0, 0, .2))

    def test_failed_takeover_uses_verified_diff_hands_only(self):
        self.session.analyze.side_effect = [RuntimeError("分支中断"), self.result(2, 0, None, inputs=self.inputs)]
        first, _, reward = self.complete()
        self.assertEqual(first["pwin"], 0)
        self.assertIsNone(reward["pwin"])
        self.assertIn("分支中断", self.errors[0])

    def test_verified_player_survives_both_branch_failures(self):
        def fail(floor, start, progress, *, inputs, on_player):
            on_player(self.hands)
            raise RuntimeError("模拟失败")
        self.session.analyze.side_effect = fail
        first, second, reward = self.complete()
        self.assertEqual([r["pwin"] for r in (first, second, reward)], [0, .2, None])
        self.assertTrue(all(r["top"][0]["ai"] for r in (first, second)))
        self.assertEqual(len(self.errors), 2)
        self.assertTrue(all("模拟失败" in e for e in self.errors))

    def test_complete_checked_cache_preferred_to_partial_estimates_from_failed_branch(self):
        def analyze(floor, start, progress, *, inputs, on_player):
            if start:
                on_player([self.hands[0], dict(self.hands[1], pwin=None, top=[], estimateError="单手失败")])
                raise RuntimeError("接管中断")
            return dict(self.result(floor, start, progress, inputs=inputs), fromCache=True)
        self.session.analyze.side_effect = analyze
        first, second, reward = self.complete()
        self.assertEqual([r["pwin"] for r in (first, second, reward)], [0, .2, None])
        self.assertEqual(len(self.errors), 1)
        self.assertIn("接管中断", self.errors[0])

    def test_one_bad_estimate_preserves_position_neighbors_and_reward(self):
        self.actions.append(dict(self.actions[-1], seq=3))
        self.hands.append(dict(self.hands[-1], seq=3, step=2, pwin=.4))
        self.hands[1].update(pwin=None, top=[], estimateError="本手估值失败")
        rows = self.complete()
        first, bad, last, reward = rows
        self.assertEqual([r["pwin"] for r in rows], [0, None, .4, .67])
        self.assertEqual(bad["observation"], "estimate_failed")
        self.assertEqual(bad["context"]["energy"], 2)
        self.assertFalse(bad["model"] or bad["top"] or bad.get("model_hash"))
        self.assertTrue(first["top"] and last["top"])
        self.assertEqual(len(self.errors), 1)
        self.assertIn("本手估值失败", self.errors[0])
        report = review.assemble_report({}, Path("unit.run"), [], [], rows, self.errors, combat_log=self.ledger)
        self.assertEqual(report["unvalued_actions"], 1)
        self.assertIsNone(report["decisions"][0].get("action_after_pwin"))
        self.assertIsNone(report["decisions"][1].get("action_after_pwin"))
        check = verify_coverage(self.ledger, report["decisions"])
        self.assertFalse(check["errors"])
        self.assertEqual((check["covered"], check["unvalued"]), (2, 1))

    def test_failure_on_confirmation_keeps_earlier_picks(self):
        self.actions[:] = [dict(self.actions[0], verb="choice_result", data=dict(indexes=[0]))]
        self.hands[0].update(phase="pick", seq=1, action=0)
        self.hands[1].update(phase="confirm", seq=1, substep=1, pwin=None, top=[], estimateError="确认失败")
        self.source.update(kind="CARDSELECT", _picker=(1,), _selected_count=1)
        self.rows.insert(0, dict(self.source, id="s:2", serial=2, _selected_count=0,
                                _chosen_index=0, chosen="选牌", decision_verb="SELECT_CARD"))
        pick, confirm, reward = self.complete()
        self.assertEqual((pick["pwin"], confirm["pwin"], reward["pwin"]), (0, None, .67))
        self.assertTrue(pick["top"])
        self.assertIsNone(confirm["choice_before_pwin"])
        self.assertFalse(confirm.get("reconstructed"))

    def test_no_partial_publication_of_unverified_input_sequence(self):
        def fail(floor, start, progress, *, inputs, on_player):
            on_player([self.hands[0], dict(self.hands[1], turn=5)])
        self.session.analyze.side_effect = fail
        first, second, reward = self.complete()
        self.assertTrue(all(row.get("pwin") is None for row in (first, second, reward)))
        self.assertTrue(any("实战记录不匹配" in message for message in self.errors))

    def test_wrong_settlement_and_failed_diff_do_not_erase_verified_hands(self):
        self.post.update(attempt="abandoned")
        self.session.analyze.side_effect = [self.result(2, 1, None, inputs=self.inputs), RuntimeError("回合中断")]
        first, second, reward = self.complete()
        self.assertEqual((first["pwin"], second["pwin"]), (0, .2))
        self.assertIsNone(reward["pwin"])
        self.assertIn("战后估值未核实", self.errors[0])
        self.assertIn("回合中断", self.errors[1])

    def test_abandoned_attempt_cannot_be_reused_for_the_same_floor(self):
        other = {2: [dict(self.attempt, attempt="abandoned")]}
        self.session._inputs.return_value = (({}, None, None, other), self.engine.name)
        first, second, reward = self.complete()
        self.session.analyze.assert_not_called()
        self.assertEqual([first["combat_seq"], second["combat_seq"]], [1, 2])
        self.assertFalse(any(r["model"] for r in (first, second, reward)))
        self.assertIn("战斗主线记录已变化", self.errors[0])

    def test_mismatched_cache_never_falls_back_to_net(self):
        for changes in (dict(modelHash="other"), dict(attempt="old"), dict(playerSteps=self.hands[:1]),
                        dict(playerSteps=[self.hands[0], dict(self.hands[1], turn=2)])):
            with self.subTest(changes=changes):
                self.session.analyze.side_effect = [
                    dict(self.result(2, mode, None, inputs=self.inputs), **changes) for mode in (1, 0)]
                first, second, reward = self.complete()
                self.assertEqual([r["observation"] for r in (first, second)], ["action_only"] * 2)
                for row in (first, second, reward):
                    self.assertIsNone(row["pwin"])
                    self.assertFalse(row["model"] or row["top"])

    def test_later_or_incomplete_rewards_are_never_replaced(self):
        for changes in (dict(serial=5), dict(won=2), dict(hp=55), dict(incomplete_group=True),
                        dict(kind="MAP"), dict(session="other"), dict(pwin=.31, model="AIow")):
            with self.subTest(changes=changes):
                self.rows[-1] = dict(self.reward, **changes)
                self.assertEqual(self.complete()[-1], self.rows[-1])

    def test_cancellation_and_model_change_close_session(self):
        self.session.analyze.side_effect = progressive.AnalysisCancelled()
        with self.assertRaises(progressive.AnalysisCancelled):
            self.complete()
        self.session.close.assert_called_once()
        self.session.resources = ("run", None, "b" * 64)
        with self.assertRaisesRegex(RuntimeError, "模型已变化"):
            self.complete()
        self.assertEqual(self.session.close.call_count, 2)


if __name__ == "__main__":
    unittest.main()
