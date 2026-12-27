"""Replay the same committed battle across processes without any real recording."""
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "SpireReviewInGame/bridge"))
import combat_baseline as cache
import combat_diagnostics as notes
import combat_replay
import review


class BaselineTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.enterContext(patch.object(review, "OUTPUT", self.root))
        self.save = self.root / "battle.save"
        self.save.write_bytes(b"save")
        self.host = self.root / "SpireHost.dll"
        self.host.write_bytes(b"1")
        (self.root / "sts2.dll").write_bytes(b"game")
        self.result = dict(ok=True, combatStarted=True, combatFinished=True, combatWon=True,
                           stepsRecorded=1, stepsConsumed=1, finalSnapshot=dict(hp=12),
                           stepFrames=[dict(action=0)], hostSteps=1)
        self.attempt = dict(attempt="last", floor=4, won=True,
                            begin=dict(start=123, seed="RUN"), end=dict(hp=12, won=True),
                            actions=[dict(seq=1, verb="end_turn", serial=18, round=3)])
        self.client = SimpleNamespace(spirehost_dll=self.host, game_dir=self.root, vocab_dir=self.root,
                                      run_baseline=Mock(return_value=(self.result, 43)))
        self.options = dict(event_choice_keys=[], disabled_melted=[], flags=2)

    def replay(self, **overrides):
        return cache.run(self.client, self.save, self.attempt, **{**self.options, **overrides})

    def test_reuse_without_recapturing_or_sharing_mutable_objects(self):
        self.assertEqual(self.replay()[1], 43)
        with patch.dict(self.attempt, _frame_files={("s", 3): self.save}):
            result, ms = self.replay()
            self.assertEqual(ms, 0)
            result["stepFrames"].clear()
        self.assertEqual(self.replay(), (self.result, 0))
        self.client.run_baseline.assert_called_once()
        self.assertEqual(self.replay(refresh=True)[1], 43)

    def test_changes_to_the_native_simulation_cannot_reuse_a_battle(self):
        self.replay()
        for opts in (dict(flags=4), dict(disabled_melted=["X"]), dict(event_choice_keys=["FIGHT"])):
            self.assertEqual(self.replay(**opts)[1], 43)
        with patch.dict(self.attempt["actions"][0], verb="play_card"):
            self.assertEqual(self.replay()[1], 43)
        with patch.dict(self.attempt, attempt="retry"):
            self.assertEqual(self.replay()[1], 43)
        self.save.write_bytes(b"other")
        self.assertEqual(self.replay()[1], 43)
        self.host.write_bytes(b"changed")
        self.assertEqual(self.replay()[1], 43)

    def test_corrupt_or_unwritable_cache_just_replays(self):
        self.replay()
        path = next(self.root.rglob("*.z"))
        path.write_bytes(b"damaged")
        with patch.object(cache, "_store", side_effect=PermissionError):
            self.assertEqual(self.replay(), (self.result, 43))
        self.assertEqual(self.replay()[1], 43)
        self.assertEqual(self.replay()[1], 0)

    def test_never_store_unfinished_or_wrong_outcomes(self):
        for state in (dict(stepsConsumed=0), dict(combatWon=False), dict(stepMismatches=["bad"]),
                      dict(abort="abort"), dict(finalSnapshot=dict(hp=13)), dict(stepFrames=[])):
            with self.subTest(state=state), patch.dict(self.result, state):
                self.assertEqual(self.replay()[1], 43)
                self.assertFalse(list(self.root.rglob("*.z")))

    def test_diagnostics_stay_local_and_do_not_change_strict_offline_checks(self):
        diff = dict(seq=1, serial=18, reason="选牌阶段不同")
        with patch.object(combat_replay, "verify_frame_digests", return_value=dict(mismatched=[diff])):
            def verify(strict):
                return combat_replay.verify_baseline(self.result, attempt=self.attempt, require_l3_match=strict)
            self.assertFalse(verify(True)["ok"])
            self.assertTrue(verify(False)["ok"])
            self.assertTrue(verify(False)["ok"])
            with patch.dict(self.result, finalSnapshot={}):
                self.assertFalse(verify(False)["ok"])
            with patch.object(Path, "open", side_effect=PermissionError):
                self.assertTrue(verify(False)["ok"])
        path = self.root / "diagnostics/replay/123-RUN.jsonl"
        entry = json.loads(path.read_text(encoding="utf8"))
        self.assertEqual([entry[k] for k in ("楼层", "回合", "操作序号", "快照", "原因")],
                         [4, 3, [1], 18, "选牌阶段不同"])
        self.assertNotIn("stepFrames", entry)
        self.assertNotIn(str(self.root), str(entry))

    def test_untrusted_seed_is_only_a_filename(self):
        self.assertIsNone(notes.log_path(self.root, 0, "A"))
        path = notes.log_path(self.root, 123, "../../other/file")
        self.assertEqual(path.parent, self.root / "diagnostics/replay")
        self.assertNotIn("..", path.name)
