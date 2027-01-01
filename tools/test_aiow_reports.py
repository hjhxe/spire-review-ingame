"""Two reports share a recording, never another model's estimates or cache."""
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch
import json
import os
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "SpireReviewInGame/bridge"))
import aiow
import aiow_rooms
import bridge
import progressive
import recording_source as source
import replay_desktop
import review
import room_replay
import target_review


class ReportTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        local = Path(directory.name)
        self.root = local / "SpireReview"
        self.run = local / "game.run"
        self.run.write_text(json.dumps(dict(seed="A", start_time=450, win=False,
                                            players=[dict(character="SILENT")])))
        marker = source.marker(self.root, "A", 450)
        marker.parent.mkdir(parents=True)
        marker.touch()
        self.adapter = SimpleNamespace(name="AIow 0.1.1 · SILENT", model_hash="a"*64)
        self.enterContext(patch.dict(os.environ, LOCALAPPDATA=str(local)))
        self.enterContext(patch.object(review, "OUTPUT", self.root))
        self.enterContext(patch.object(review, "search_game", return_value=None))
        self.enterContext(patch.object(review, "list_runs", return_value=[self.run]))
        self.enterContext(patch.object(review, "review_ready", return_value=True))
        self.discover = self.enterContext(patch.object(aiow, "discover", return_value=self.adapter))
        self.build = self.enterContext(patch.object(progressive, "analyze"))
        self.net = self.root / "reports" / source.BUCKET[source.CURRENT] / source.report_name(self.run)
        self.other = self.root / "reports" / source.AIOW_BUCKET / self.net.name
        self.cancel = local / "cancel"

    def data(self, native=True):
        name = self.adapter.name if native else "SpireNet"
        row = dict(id="1", model=name, pwin=.6 if native else .4,
                   model_hash=self.adapter.model_hash if native else "b"*64)
        point = dict(row, review_kind="choice", review_source="1", choice_results=[dict(win=.5), dict(win=.6)])
        return dict(decisions=[row], points=[point], model=[name], warnings=[],
                    room_replay_revision=room_replay.REVISION)

    def analyze(self, engine="aiow", refresh=False, deep=None):
        args = SimpleNamespace(run=self.run, source=source.select(self.run), engine=engine, refresh=refresh,
                               deep=deep, progressive=True, cancel=self.cancel, priority=self.root / "priority",
                               preview=self.root / "preview")
        return bridge.analyze_run(args, lambda _: None)

    def test_two_reports_one_row_reopen_without_loading_model(self):
        self.build.return_value = self.data(False)
        self.analyze("spirenet")
        original = self.net.read_bytes()
        self.build.return_value = self.data()
        self.analyze()
        self.assertEqual(original, self.net.read_bytes())
        self.assertTrue(self.other.is_file())
        self.discover.side_effect = AssertionError("reading must not require AIow")
        self.build.side_effect = AssertionError("reading must not run analysis")
        for engine, win in (("aiow", .6), ("spirenet", .4), ("aiow", .6)):
            report = self.analyze(engine)
            self.assertTrue(report["from_cache"])
            self.assertEqual(report["report_engine"], engine)
            self.assertEqual(report["decisions"][0]["pwin"], win)
        [item] = bridge.run_list()["runs"]
        self.assertEqual((item["saved_format"], item["aiow_saved_format"]), (24, 24))
        self.assertEqual(item["aiow_saved_bucket"], source.AIOW_BUCKET)

    def test_aiow_only_survives_loss_of_original_recording_and_wrong_bucket(self):
        self.build.return_value = self.data()
        self.analyze()
        source.marker(self.root, "A", 450).unlink()
        self.assertEqual(source.select(self.run).engine, source.CURRENT)
        self.assertIsNone(source.select(self.run).saved)
        self.net.parent.mkdir(parents=True)
        self.net.write_bytes(self.other.read_bytes())
        self.assertIsNone(source.select(self.run).saved)
        self.assertTrue(self.analyze()["from_cache"])

    def test_wrong_run_or_invalid_model_is_not_a_saved_report(self):
        self.build.return_value = self.data()
        report = self.analyze()
        for change in (dict(report_engine="spirenet"), dict(report_run_hash="a"*64),
                       dict(report_model_hash=""), dict(report_model_hash="b"*64)):
            self.other.write_text(json.dumps(dict(report, **change)))
            self.assertIsNone(source.aiow_report(self.root / "reports", self.other.name))
        self.other.write_text("{")
        self.assertEqual(bridge.run_list()["runs"][0]["aiow_saved_format"], 0)

    def test_cancel_failed_refresh_and_missing_alternatives_preserve_both_files(self):
        self.build.return_value = self.data(False)
        self.analyze("spirenet")
        self.build.return_value = self.data()
        self.analyze()
        before = self.net.read_bytes(), self.other.read_bytes()
        for field in ("live_result", "model_hash", "model"):
            data = self.data()
            data["decisions"][0][field] = True
            self.build.return_value = data
            with self.assertRaisesRegex(RuntimeError, "估值来源"):
                self.analyze(refresh=True)
        data = self.data()
        data["points"][0]["choice_results"] = []
        self.build.return_value = data
        with self.assertRaisesRegex(RuntimeError, "备选"):
            self.analyze(refresh=True)
        self.build.return_value = dict(self.data(), replay_failure="中断")
        with self.assertRaisesRegex(RuntimeError, "中断"):
            self.analyze(refresh=True)
        self.build.side_effect = lambda *a, **kw: self.cancel.touch() or self.data()
        with self.assertRaises(progressive.AnalysisCancelled):
            self.analyze(refresh=True)
        self.assertEqual(before, (self.net.read_bytes(), self.other.read_bytes()))

    def test_extending_targets_pins_the_model_and_leaves_net_untouched(self):
        self.build.return_value = self.data(False)
        self.analyze("spirenet")
        saved = self.net.read_bytes()
        self.build.return_value = self.data()
        self.analyze()
        with patch.object(target_review, "expand", return_value=self.data()) as expand:
            for target in ("1", "*"):
                self.analyze(deep=target)
                self.assertEqual(expand.call_args.args[3], target)
                self.assertIs(expand.call_args.kwargs["aiow_engine"], self.adapter)
            self.discover.return_value = SimpleNamespace(model_hash="b"*64)
            with self.assertRaisesRegex(RuntimeError, "不能追加"):
                self.analyze(deep="1")
            self.assertEqual(expand.call_count, 2)
        self.assertEqual(saved, self.net.read_bytes())

    def test_workshop_change_during_generation_does_not_commit(self):
        self.build.return_value = self.data()
        self.discover.side_effect = [self.adapter, SimpleNamespace(model_hash="f"*64)]
        with self.assertRaisesRegex(RuntimeError, "文件发生变化"):
            self.analyze()
        self.assertFalse(self.other.exists())

    def test_legacy_recording_never_starts_aiow(self):
        args = SimpleNamespace(run=self.run, engine="aiow", source=source.Source(source.LEGACY))
        with self.assertRaisesRegex(RuntimeError, "0.15"):
            bridge.analyze_run(args, lambda _: None)
        self.discover.assert_not_called()

    def test_cached_fight_does_not_open_aiow_and_miss_rejects_a_different_model(self):
        session = bridge.CombatSession(SimpleNamespace(run=self.run, engine="aiow", model_hash="b"*64))
        with (patch.object(bridge, "_load_combat_recording", return_value=(review.read_json(self.run),)),
              patch.object(bridge, "_resolve_combat_engine", return_value=()),
              patch.object(session, "_fight", return_value=(None, None, {}, None)),
              patch.object(session, "_identity", return_value={}),
              patch.object(session, "_cached", side_effect=[dict(ok=True), None])):
            self.assertTrue(session.analyze(2, 1, lambda _: None)["ok"])
            self.discover.assert_not_called()
            with self.assertRaisesRegex(RuntimeError, "无法为旧报告补算"):
                session.analyze(2, 0, lambda _: None)


class RoomTests(unittest.TestCase):
    def test_routes_require_the_exact_legal_exits(self):
        choices = {1: (None, "left"), 3: (None, "right")}
        routes = [dict(row=1, pwin=.39), dict(row=3, pwin=.59)]
        row = dict(ai_action=3)
        aiow_rooms.RoomModel.route_scores(row, dict(routes=routes), choices, 1)
        self.assertEqual([v["win"] for v in row["route_options"]], [.59, .39])
        self.assertTrue(row["route_options"][1]["played"])
        self.assertTrue(row["route_options"][0]["ai"])
        for wrong in (routes[:1], routes*2, [routes[0], dict(row=2, pwin=.6)],
                      [routes[0], dict(row=3, pwin=True)]):
            row = {}
            aiow_rooms.RoomModel.route_scores(row, dict(routes=wrong), choices, 1)
            self.assertTrue(row["replay_status"])
            self.assertNotIn("route_options", row)

    def test_room_response_rejects_illegal_actions_and_non_probabilities(self):
        backend = object.__new__(aiow_rooms.RoomModel)
        backend.adapter = SimpleNamespace(name="AIow 0.1.1")
        backend.model_hash = "d"*64
        frame = SimpleNamespace(n_actions=1)
        reply = dict(action=0, pwin=.4, actions=[dict(row=0, prob=1)])
        frame.aiow = dict(aiow=reply)
        self.assertEqual(backend.read_prediction(frame)["model_hash"], backend.model_hash)
        for change in (dict(action=1), dict(pwin=float("nan")), dict(actions=[dict(row=1, prob=1)])):
            frame.aiow = dict(aiow=dict(reply, **change))
            with self.assertRaises(ValueError):
                backend.read_prediction(frame)

    def test_no_live_recommendation_in_aiow_preview_or_unverified_room(self):
        from test_choice_flow import record, Backend
        event = record(1, "MAP", "map", action="TRAVEL")
        event[4].update(pwin=.7, top3=[dict(row=0, prob=1, label="foreign")])
        for native in (False, True):
            backend = Backend()
            backend.native_predictions = native
            backend.room_prediction = Mock(return_value=dict(reason="unverified"))
            backend.recorded_result = Mock(side_effect=AssertionError("live estimates forbidden"))
            backend.evaluate = Mock(return_value={})
            [(row, _)] = list(review.scan_frames(Path("sample"), [], backend, {}, "SILENT", [],
                                                 prepared=[event], recorded_estimates=native))
            self.assertIsNone(row["pwin"])
            self.assertEqual(row["top"], [])
            self.assertIsNone(row["ai_action"])
            backend.recorded_result.assert_not_called()
            if native:
                self.assertEqual(row["replay_status"], "unverified")

    def test_desktop_replay_never_leaks_previous_prediction(self):
        client = object.__new__(replay_desktop.DesktopReplay)
        client.failed, client.job, client.pipe = False, object(), Mock()
        client.pipe.receive.side_effect = [dict(frame="YQ==", prediction=dict(aiowAuto=0)), dict(frame="Yg==")]
        self.assertEqual(client.request(Path("x"), [], 1, aiow_config={"character":"silent"}), b"a")
        self.assertEqual(client.prediction, {"aiowAuto":0})
        self.assertEqual(len(client.pipe.send.call_args.args[0]), 9)
        self.assertEqual(client.request(Path("x"), [], 1), b"b")
        self.assertEqual(client.prediction, {})
        self.assertEqual(len(client.pipe.send.call_args.args[0]), 8)


if __name__ == "__main__":
    unittest.main()
