"""Replay frames use the official Advisor encoding without a second refusal protocol."""
import io
import json
from pathlib import Path
from queue import Queue
from types import SimpleNamespace
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "SpireReviewInGame/bridge"))
from room_replay import ReplayProcess


class ReplayProtocolTests(unittest.TestCase):
    def test_returned_frame_and_evidence_pass_through_unchanged(self):
        replay = ReplayProcess(Path("unused"))
        replay.process = SimpleNamespace(stdin=io.StringIO())
        replay.messages = Queue()
        replay.messages.put(json.dumps({"frame": "AQID", "evidence": {"digest": "test"}, "error": None}))
        self.assertEqual(replay.request(Path("test.save"), [], 0), b"\x01\x02\x03")
        self.assertEqual(replay.evidence, {"digest": "test"})

    def test_missing_checkpoint_probe_still_returns_no_frame(self):
        replay = ReplayProcess(Path("unused"))
        replay.process = SimpleNamespace(stdin=io.StringIO())
        replay.messages = Queue()
        replay.messages.put(json.dumps({"error": "File not found", "frame": None}))
        self.assertIsNone(replay.request(Path("missing.save"), [], 0))


if __name__ == "__main__":
    unittest.main()
