"""Verified replay boundaries and engine isolation, with no game installation."""
import base64
from contextlib import closing
import hashlib
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "SpireReviewInGame/bridge"))
import aiow
import aiow_steps
import bridge
import combat_diff
import combat_replay
import combat_steps
import post_combat
import review


class BranchTests(unittest.TestCase):
    def test_prefix_and_first_turn_must_match_and_all_replies_must_be_present(self):
        digest = hashlib.sha256(b"second").hexdigest().upper()
        frame = base64.b64encode(bytes(64) + b"second").decode()
        baseline = dict(openingDigest="first", stepFrames=[dict(turn=2, frame=frame)])
        result = dict(ok=True, aiowObservedSteps=1, modelSteps=1, aiowOpeningDigest=digest,
                      turns=[dict(turn=2, actions=[dict(row=0)])])
        aiow_steps.verify_branch(baseline, result, 2)
        for changes in (dict(aiowOpeningDigest="other"), dict(modelSteps=2), dict(aiowObservedSteps=0),
                        dict(turns=[]), dict(turns=[dict(turn=1, actions=[{}])])):
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                aiow_steps.verify_branch(baseline, dict(result, **changes), 2)
        result.update(turns=[dict(turn=1, actions=[{}])], aiowOpeningDigest="first")
        aiow_steps.verify_branch(baseline, result, 1)
        with self.assertRaises(ValueError):
            aiow_steps.verify_branch(baseline, dict(result, aiowOpeningDigest=digest), 1)

    def test_multiple_picks_do_not_borrow_values_from_other_actions(self):
        steps = [dict(step=i, seq=1 if i < 3 else 2, turn=1, action=1, substep=i % 3, phase=phase,
                      aiow=dict(pwin=i / 10, action=0, actions=[dict(row=0, prob=1)]))
                 for i, phase in enumerate(("pick", "pick", "confirm", "action"))]
        baseline = dict(stepFrames=steps, resolvedHostActions=[1] * 4)
        decoder = self.enterContext(patch.object(review, "RecordingBackend"))
        self.enterContext(patch.object(review, "game_choice_titles", return_value={}))
        self.enterContext(patch.object(combat_steps, "decode_verified_steps",
                          return_value=([SimpleNamespace(n_actions=2)] * 4, [range(3), range(3, 4)])))
        self.enterContext(patch.object(combat_replay, "attach_step_context"))
        rank = self.enterContext(patch.object(combat_diff, "model_recommendations", return_value=[dict(ai=True, label="结束回合")]))
        result = aiow_steps.player_steps(baseline, {}, SimpleNamespace(advisor=Path(".")), lambda: None)
        decoder.assert_called_once()
        self.assertEqual(rank.call_args.args[-2:], (0, 1))
        self.assertEqual([r["afterPwin"] for r in result], [.1, .2, .3, None])
        self.assertEqual(result[2]["choiceBeforePwin"], 0)
        self.assertNotIn("choiceBeforePwin", result[3])
        rank.side_effect = [rank.return_value, [dict(ai=True, label="")], rank.return_value, rank.return_value]
        damaged = aiow_steps.player_steps(baseline, {}, SimpleNamespace(advisor=Path(".")), lambda: None)
        self.assertEqual([h["pwin"] for h in damaged], [0, None, .2, .3])
        rank.side_effect = None
        for i, change in ((2, {}), (1, dict(aiowError="编码失败")), (1, dict(aiow=dict(pwin=.9, action=9)))):
            with self.subTest(i=i, change=change), patch.dict(steps[i], change):
                if "aiow" not in change:
                    steps[i].pop("aiow")
                partial = aiow_steps.player_steps(baseline, {}, SimpleNamespace(advisor=Path(".")), lambda: None)
                self.assertTrue(aiow_steps.valid_steps(partial))
                self.assertEqual([r["pwin"] for r in partial], [None if j == i else j / 10 for j in range(4)])
                self.assertFalse(partial[i]["top"])
                self.assertTrue(partial[i]["estimateError"])
                self.assertIsNone(partial[i - 1]["afterPwin"])
                self.assertIsNone(partial[i]["afterPwin"])
                self.assertNotIn("choiceBeforePwin", partial[2])
                self.assertTrue(partial[3]["top"])
                for bad in (dict(pwin=.5), dict(top=[dict(ai=True)]), dict(estimateError=""), dict(afterPwin=.4)):
                    with patch.dict(partial[i], bad):
                        self.assertFalse(aiow_steps.valid_steps(partial))
        baseline["resolvedHostActions"][2] = 0
        with self.assertRaisesRegex(ValueError, "操作序列"):
            aiow_steps.player_steps(baseline, {}, SimpleNamespace(advisor=Path(".")), lambda: None)

    def test_reward_uses_only_own_validated_estimate(self):
        attempt = dict(floor=2, attempt="A", end=dict(won=True, hp=12))
        baseline = dict(combatWon=True, finalSnapshot=dict(hp=12), aiowReward=.51)
        takeover = dict(combatWon=True, aiowReward=.79)
        def compare():
            return post_combat.compare_aiow({}, 2, attempt, None, baseline, takeover)
        with patch.object(post_combat, "_reward", return_value=b"checked") as check:
            self.assertEqual(compare(), dict(player=.51, ai=.79, victory=False, attempt="A"))
            self.assertEqual(check.call_count, 2)
            for value in (None, True, -1, float("nan")):
                with patch.dict(takeover, aiowReward=value), self.assertRaises(ValueError):
                    compare()
        with patch.object(post_combat, "_reward", side_effect=ValueError("wrong frame")), self.assertRaises(ValueError):
            compare()


class SessionTests(unittest.TestCase):
    def test_only_aiow_full_battle_replaces_the_old_reward_cache(self):
        common = dict(run_hash="run", floor=2, checkpoint_hash="save", action_prefix_hash="moves",
                      model_hash="model", replay_revision=43, settlement="end")
        aiow = dict(common, engine="aiow", attempt="A")
        identify = bridge.CombatSession._identity
        full = identify(aiow, 1)
        previous = dict(full, postCombat=1)
        self.assertEqual(full["postCombat"], 2)
        self.assertNotEqual(combat_diff.cache_path_for(full), combat_diff.cache_path_for(previous))
        self.assertEqual(identify(common, 1)["postCombat"], 1)
        for args in (common, aiow):
            for start, limit in ((0, 0), (1, 1), (2, 0)):
                self.assertNotIn("postCombat", identify(args, start, limit))

    def test_player_ready_before_both_failed_simulations_and_never_on_bad_replay(self):
        session = self.enterContext(closing(bridge.CombatSession(SimpleNamespace(engine="aiow"))))
        session.engine = SimpleNamespace(aiow_config={})
        session.client = Mock()
        inputs = (({}, None), "AIow")
        common = dict(run_hash="run", floor=2, checkpoint_hash="save", action_prefix_hash="moves",
                      model_hash="model", replay_revision=43, settlement="end", engine="aiow", attempt="A")
        attempt = dict(attempt="A", actions=[{}], won=True, end=dict(won=True, hp=10))
        session._fight = Mock(return_value=(attempt, Path("save"), common, "key"))
        self.enterContext(patch.object(bridge, "_extract_disabled_melted", return_value=[]))
        good = dict(ok=True, combatStarted=True, combatFinished=True, combatWon=True,
                    stepsRecorded=1, stepsConsumed=1, finalSnapshot=dict(hp=10), turnStartSnapshots={"1": {}})
        session.client.run_baseline.return_value = good, 1
        steps = [dict(pwin=.4)]
        decode = self.enterContext(patch.object(aiow_steps, "player_steps", return_value=steps))
        save = self.enterContext(patch.object(combat_diff, "save_cached"))
        # Displaying a valid branch is fine. Regenerating a report retries its failed hand.
        partial = dict(playerSteps=[dict(estimateError="曾经失败")])
        session._cached = Mock(return_value=partial)
        self.assertIs(session.analyze(2, 1, lambda _: None, inputs=inputs), partial)
        session.client.run_baseline.assert_not_called()
        events = []
        def stopped(*args, **kwargs):
            events.append("branch")
            return dict(ok=False, error="模拟失败"), 1
        session.client.run_takeover.side_effect = stopped
        for start in (1, 0):
            with self.assertRaisesRegex(RuntimeError, "模拟失败"):
                session.analyze(2, start, lambda _: None, inputs=inputs, on_player=events.append)
        self.assertEqual(events, [steps, "branch", steps, "branch"])
        session.client.run_baseline.assert_called_once()
        session.client.run_baseline.return_value = dict(good, finalSnapshot=dict(hp=9)), 1
        with self.assertRaisesRegex(bridge.BaselineError, "final HP"):
            session.analyze(2, 1, lambda _: None, inputs=inputs, refresh=True, on_player=events.append)
        self.assertEqual(len(events), 4)
        self.assertEqual(decode.call_count, 2)
        save.assert_not_called()

    def test_aiow_cache_rejects_net_and_changed_inputs(self):
        common = dict(run_hash="run", floor=2, checkpoint_hash="save", action_prefix_hash="moves",
                      model_hash="model", replay_revision=43, settlement="end")
        ident = bridge.CombatSession._identity
        key = ident(dict(common, engine="aiow", attempt="A"), 0)
        net = ident(common, 0)
        self.assertNotIn("engine", net)
        self.assertNotEqual(combat_diff.cache_path_for(net).parent, combat_diff.cache_path_for(key).parent)
        for change in (dict(model_hash="other"), dict(settlement="death"), dict(attempt="B")):
            changed = dict(common, engine="aiow", attempt="A")
            changed.update(change)
            self.assertNotEqual(key, ident(changed, 0))
        result = dict(ok=True, floor=2, model="m", modelHash="model", engine="aiow", attempt="A",
                      playerSteps=[dict(step=0, seq=1, substep=0, turn=1, pwin=.51, top=[dict(ai=True)])],
                      mode="diff", turns=[dict(ok=True)], totalTurns=1)
        with patch.object(combat_diff, "load_cached", return_value=dict(result=result)):
            self.assertTrue(bridge.CombatSession._cached(key, "m")["fromCache"])
            self.assertIsNone(bridge.CombatSession._cached(net, "m"))
            for change in (dict(engine="spirenet"), dict(attempt="B"), dict(playerSteps=[]), dict(modelHash="bad")):
                with patch.dict(result, change):
                    self.assertIsNone(bridge.CombatSession._cached(key, "m"))

    def test_missing_aiow_never_loads_net_or_creates_worker(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        args = SimpleNamespace(engine="aiow", run=root / "test.run")
        with self.assertRaisesRegex(ValueError, "0.15"):
            bridge.CombatSession(args, legacy=Mock())
        recording = (dict(players=[dict(character="CHARACTER.SILENT")]), None, None, None)
        self.enterContext(patch.object(bridge, "_load_combat_recording", return_value=recording))
        self.enterContext(patch.object(bridge, "_resolve_combat_engine", return_value=()))
        self.enterContext(patch.object(review, "search_game", return_value=root / "mods/SpireAdvisor"))
        net = self.enterContext(patch.object(bridge, "_resolve_model_ckpt"))
        host = self.enterContext(patch.object(bridge, "_create_combat_client"))
        with closing(bridge.CombatSession(args)) as session:
            with self.assertRaisesRegex(RuntimeError, "AIow"):
                session.analyze(2, 1, lambda _: None)
        net.assert_not_called()
        host.assert_not_called()
