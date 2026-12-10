"""Cancellation must close replay and never replace a completed report."""
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch, Mock
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "SpireReviewInGame/bridge"))
import bridge
import progressive


class CancellationTests(unittest.TestCase):
    def test_cancel_closes_replay_and_preserves_saved_result(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            run = root / "sample.run"
            run.write_text("{}")
            destination = root / "saved.json"
            destination.write_bytes(b"previous completed report")
            marker = root / "cancel"
            args = SimpleNamespace(run=run, cancel=marker, refresh=True, progressive=True,
                                   priority=root / "priority", preview=root / "preview")
            replay = Mock()

            def cancel_during_analysis(*positional):
                marker.touch()
                positional[-1]()

            with patch.object(bridge.saved_reports, "path_for", return_value=destination), \
                    patch.object(bridge.saved_reports, "load", return_value=None), \
                    patch.object(bridge.review, "search_game", return_value=None), \
                    patch.object(progressive.room_replay, "available", return_value=True), \
                    patch.object(progressive.room_replay, "RoomReplay", return_value=replay), \
                    patch.object(progressive, "_analyze", side_effect=cancel_during_analysis), \
                    patch.object(bridge.saved_reports, "save") as save:
                with self.assertRaises(progressive.AnalysisCancelled):
                    bridge.analyze_run(args, lambda _: None)
                replay.close.assert_called_once()
                save.assert_not_called()
                self.assertEqual(destination.read_bytes(), b"previous completed report")

    def test_stop_after_calculation_still_prevents_save(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            marker = root / "cancel"
            args = SimpleNamespace(run=root / "a.run", cancel=marker, progressive=False, refresh=True)

            def finish(*args, **kwargs):
                marker.touch()
                return {"decisions": [{"pwin": .5, "model": "model"}]}

            with patch.object(bridge.saved_reports, "path_for", return_value=root / "saved.json"), \
                    patch.object(bridge.saved_reports, "load", return_value=None), \
                    patch.object(bridge.review, "search_game", return_value=None), \
                    patch.object(bridge.review, "build_report", side_effect=finish), \
                    patch.object(bridge.saved_reports, "save") as save:
                with self.assertRaises(progressive.AnalysisCancelled):
                    bridge.analyze_run(args, lambda _: None)
                save.assert_not_called()

    def test_cleanup_failure_is_not_reported_as_successful_cancel(self):
        replay = Mock()
        replay.close.side_effect = RuntimeError("shutdown failed")
        with patch.object(progressive.review, "read_json", return_value={}), \
                patch.object(progressive.room_replay, "available", return_value=True), \
                patch.object(progressive.room_replay, "RoomReplay", return_value=replay), \
                patch.object(progressive, "_analyze", side_effect=progressive.AnalysisCancelled):
            with self.assertRaisesRegex(RuntimeError, "shutdown failed"):
                progressive.analyze(Path("a.run"), None, None, None, None)


if __name__ == "__main__":
    unittest.main()
