"""The game limits completed runs across profiles before applying sidebar filters."""
import contextlib
import io
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "SpireReviewInGame/bridge"))
import bridge
import recording_source as recordings
import review


class RunRangeTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.home = Path(temp.name)
        self.enterContext(patch.object(review, "ROAMING", self.home))
        self.enterContext(patch.object(review, "OUTPUT", self.home / "SpireReview"))
        self.enterContext(patch.object(review, "search_game", return_value=None))

    def put(self, rank, record):
        profile = "modded/profile2" if rank % 2 else "profile1"
        path = self.home / "SlayTheSpire2/steam/1" / profile / "saves/history" / f"{rank}.run"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(record if isinstance(record, str) else json.dumps(record), encoding="utf8")
        stamp = 1800000000 - rank
        os.utime(path, (stamp, stamp))
        return path

    def cli(self, *args):
        out = self.home / "index.json"
        with patch.object(sys, "argv", ["bridge.py", "list", "--output", str(out), *args]):
            parser, command = bridge.parse_command()
            bridge.main(parser, command)
        return json.loads(out.read_bytes())

    def test_cli_keeps_the_same_prefix_across_profiles_characters_and_outcomes(self):
        for i in range(1, 53):
            role = "IRONCLAD" if i % 2 == 0 else "SILENT"
            self.put(i, dict(win=i % 3 == 0, was_abandoned=i % 3 == 1, seed="TEST", start_time=i,
                             players=[dict(character=role)], modifiers=["TEST"] if i == 2 else []))
        self.put(-2, "{")
        self.put(-1, dict(players=[{}]))
        self.put(0, dict(win=False, players=[None]))
        all_runs = self.cli()["runs"]
        self.assertEqual([int(Path(row["path"]).stem) for row in all_runs], list(range(1, 53)))
        self.assertEqual(self.cli("--run-limit", "0")["runs"], all_runs)
        for limit in (20, 50):
            with self.subTest(limit=limit):
                rows = self.cli("--run-limit", str(limit))["runs"]
                self.assertEqual(rows, all_runs[:limit])
                self.assertEqual([r["outcome"] for r in rows[:3]], ["abandoned", "lost", "won"])
                self.assertIn("词条", rows[1]["unsupported_reason"])

    def test_lookup_failure_does_not_consume_a_slot_and_older_runs_are_untouched(self):
        paths = [self.put(i, dict(win=True, players=[{}])) for i in range(1, 23)]
        index = recordings.Index(review.OUTPUT)
        with patch.object(recordings, "Index", return_value=index), \
                patch.object(index, "identify", side_effect=[OSError("unreadable")] +
                             [recordings.Source(recordings.CURRENT)] * 20) as identify, \
                patch.object(review, "read_json", wraps=review.read_json) as read:
            rows = bridge.run_list(20)["runs"]
        self.assertEqual([row["path"] for row in rows], list(map(str, paths[1:21])))
        self.assertEqual([call.args[0] for call in read.call_args_list], paths[:21])
        self.assertEqual([call.args[0] for call in identify.call_args_list], paths[:21])

    def test_short_history(self):
        self.assertEqual(bridge.run_list(20)["runs"], [])
        self.put(1, dict(win=False, players=[{}]))
        self.assertEqual(bridge.run_list(50), bridge.run_list())

    def test_invalid_limit_is_rejected(self):
        with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as result:
            self.cli("--run-limit", "51")
        self.assertEqual(result.exception.code, 2)


if __name__ == "__main__":
    unittest.main()
