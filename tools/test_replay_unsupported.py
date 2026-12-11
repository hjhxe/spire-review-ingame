"""The host must not silently discard its reason for refusing an estimate."""
import io
import json
from pathlib import Path
from queue import Queue
from types import SimpleNamespace
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "SpireReviewInGame/bridge"))
from room_replay import ReplayProcess


class ReplayRefusalTests(unittest.TestCase):
    def test_unsupported_state_keeps_reason_and_cannot_return_a_frame(self):
        replay = ReplayProcess(Path("unused"))
        replay.process = SimpleNamespace(stdin=io.StringIO())
        replay.messages = Queue()
        reason = "当前 Advisor 词表未收录局面字段：var_name/test；未生成备选胜率。"
        replay.messages.put(json.dumps({"unsupported": reason, "frame": "AAAA"}))
        with self.assertRaisesRegex(RuntimeError, "var_name/test"):
            replay.request(Path("test.save"), [], 0)

    def test_missing_checkpoint_probe_still_returns_no_frame(self):
        replay = ReplayProcess(Path("unused"))
        replay.process = SimpleNamespace(stdin=io.StringIO())
        replay.messages = Queue()
        replay.messages.put(json.dumps({"error": "File not found", "frame": None}))
        self.assertIsNone(replay.request(Path("missing.save"), [], 0))


if __name__ == "__main__":
    unittest.main()
