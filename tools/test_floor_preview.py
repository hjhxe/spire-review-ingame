"""First-open history and recorded chart updates never stand in for a full report."""
from pathlib import Path
import hashlib
import json
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "SpireReviewInGame/bridge"))
import bridge
import floor_preview
import progressive
import review
from run_journal import JournalError


class PreviewTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.run = dict(seed="preview", start_time=1234, players=[dict(character="CHARACTER.REGENT")],
                        map_point_history=[[
                            dict(map_point_type="unknown", rooms=[dict(room_type="event", model_id="EVENT.TEST")],
                                 player_stats=[dict(current_hp=0, max_hp=50, current_gold=0,
                                                    card_choices=[dict(card=dict(id="CARD.A"), was_picked=True),
                                                                  dict(card=dict(id="CARD.B"), was_picked=False)])]),
                            dict(map_point_type="monster", rooms=[dict(model_id="ENCOUNTER.WORM")])]])
        self.path = self.root / "1234.run"
        self.path.write_text(json.dumps(self.run), encoding="utf8")
        self.names = dict(card={"A": "甲", "B": "乙"}, event={"TEST": "事件名"}, encounter={"WORM": "怪物"})
        self.sent = []
        self.frame = SimpleNamespace(payload=b"observation", n_actions=1)
        self.directory = self.root / "decision-results"
        self.directory.mkdir()

    def start(self):
        return floor_preview.FloorPreview(self.run, self.path, review.historic_floors(self.run, self.names),
                                          self.names, self.sent.append)

    def test_native_history_before_journal_failure_never_final(self):
        mod = self.root / "mods/SpireAdvisor"
        with patch.object(review, "game_choice_titles", return_value=self.names), \
                patch.object(review, "OUTPUT", self.root), self.assertRaises(JournalError):
            progressive.analyze(self.path, mod, self.sent.append, lambda: (0, ""), lambda _: None,
                                floor_preview=True)
        initial, = self.sent
        self.assertTrue(initial["floor_preview"])
        self.assertNotIn("decisions", initial)
        self.assertNotIn("saved_at", initial)
        a, b = initial["points"]
        self.assertEqual((a["review_label"], b["review_label"]), ("事件名", "怪物"))
        self.assertEqual(a["effects"], ["血量  0/50", "金币  0", "选牌  甲"])
        self.assertIsNone(b["pwin"])

    def reply(self, serial, **changes):
        result = dict(ok=True, id=serial, n_actions=1, actions=[dict(row=0, prob=1, banned=False)],
                      pwin=.75, model="test", model_file="test.pt")
        data = dict(session="s", serial=serial, schema=1, peek=False, result=result, weights="A"*64,
                    sha=hashlib.sha256(self.frame.payload).hexdigest().upper())
        data.update(changes)
        with (self.directory/"s.jsonl").open("a", encoding="utf8") as f:
            f.write(json.dumps(data) + "\n")

    def plan(self):
        return SimpleNamespace(root=self.root, active=lambda e: True, frames={
            ("s", i): dict(floor=1 if i<4 else 2, stream="one", peek=i==1) for i in range(1, 5)})

    def test_batched_updates_keep_initial_history_immutable(self):
        for serial in (1, 2, 3, 4):
            self.reply(serial)
        with patch.object(floor_preview, "monotonic", return_value=0) as clock:
            preview = self.start()
            accept = preview.observe(self.plan())
            clock.return_value = 1
            accept(("s", 1), self.frame)
            self.assertEqual(len(self.sent), 1)
            accept(("s", 2), self.frame)
            accept(("s", 4), self.frame)
            self.assertEqual(len(self.sent), 2)
            preview.flush()
            preview.flush()
        self.assertEqual([[p["pwin"] for p in r["points"]] for r in self.sent],
                         [[None, None], [.75, None], [.75, .75]])

    def test_missing_first_snapshot_never_uses_a_later_one(self):
        self.reply(3)
        preview = self.start()
        preview.observe(self.plan())(("s", 3), self.frame)
        preview.flush()
        self.assertEqual(len(self.sent), 1)

    def test_duplicate_or_mismatched_result_is_a_gap(self):
        for changed in (dict(sha="B"*64), dict(weights=""), dict(peek=True), dict()):
            with self.subTest(changed=changed):
                (self.directory/"s.jsonl").unlink(missing_ok=True)
                self.reply(2, **changed)
                if not changed:
                    self.reply(2)
                preview = self.start()
                preview.observe(self.plan())(("s", 2), self.frame)
                self.assertIsNone(preview.points[1]["pwin"])

    def test_do_not_join_weight_changes_or_unsafe_floors(self):
        self.reply(2)
        self.reply(4, weights="B"*64)
        preview = self.start()
        accept = preview.observe(self.plan())
        for serial in (2, 4):
            accept(("s", serial), self.frame)
        self.assertIsNotNone(preview.points[1]["pwin"])
        self.assertIsNone(preview.points[2]["pwin"])
        plan = self.plan()
        plan.active = lambda _: False
        preview = self.start()
        preview.observe(plan)(("s", 2), self.frame)
        self.assertIsNone(preview.points[1]["pwin"])

    def test_refresh_keeps_previous_report_visible(self):
        args = SimpleNamespace(run=self.path, cancel=None, refresh=True, progressive=True,
                               floor_preview=True, preview=self.root/"preview", priority=self.root/"priority")
        old = dict(title="saved", room_replay_revision=43)
        with patch.object(bridge.saved_reports, "load", return_value=old), \
                patch.object(progressive, "analyze", side_effect=progressive.AnalysisCancelled) as analyze, \
                self.assertRaises(progressive.AnalysisCancelled):
            bridge.analyze_run(args, lambda _: None)
        self.assertFalse(analyze.call_args.kwargs.get("floor_preview"))
        self.assertEqual(json.loads(args.preview.read_bytes())["title"], "saved")


if __name__ == "__main__":
    unittest.main()
