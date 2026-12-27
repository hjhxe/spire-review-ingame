"""Exercise independent floor dispatch and actual Windows spawn/pipe teardown, without loading a model."""
import multiprocessing as mp
import os
from pathlib import Path
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "SpireReviewInGame/bridge"))
import floor_parallel as parallel
import progressive


def _fixtures():
    groups, rows = {}, {}
    for session, floor, serial, count in [("a", 1, 1, 3), ("a", 2, 4, 2), ("b", 2, 1, 1)]:
        key = floor, Path(session)
        groups[key] = []
        for step in range(serial, serial + count):
            source = f"{session}:{step}"
            rows[source] = dict(id=source, session=session, floor=floor, serial=step, pwin=None)
            groups[key].append((Path("dummy"), step, "COMBAT", False))
    rows["a:4"]["choice_status"] = "completed"
    rows["b:1"]["route_options"] = [{"label": "route"}]
    return groups, rows


def _fake_dependencies():
    """Inject only dependencies in spawned children, retaining the real worker loop."""
    sys.modules["torch"] = SimpleNamespace(get_num_threads=lambda: 4, set_num_threads=lambda n: None)
    parallel.review.RecordingBackend = lambda mod: SimpleNamespace(vocab=lambda: "official vocab")

    class Backend:
        def __init__(self, mod, models):
            self.engine = None

    parallel.review.SpireNetBackend = Backend

    def scan(folder, entries, backend, logs, character, errors, *, tracker, **kwargs):
        floor = int(tracker.rsplit(":", 1)[1])
        if kwargs["ledger_vocab"] != "official vocab":
            raise AssertionError("worker did not provide pre-inference vocabulary")
        errors.append(f"{folder.name}-{floor}")

        def compare():
            yield
            return [{"win": .77}]

        for _, serial, *_ in entries:
            key = f"{folder.name}:{serial}"
            row = dict(id=key, floor=floor, session=folder.name, serial=serial, pwin=serial / 100)
            yield row, [(key, "estimates", compare())]

    parallel.review.scan_frames = scan


def _config():
    return (Path("mod"), Path("advisor"), "role", None, {}, {}, None, None, False)


class FloorTests(unittest.TestCase):
    def test_full_previews_coalesce_and_flush_before_step_reconstruction(self):
        sent = []
        previews = progressive._Previews(lambda: sent.append(now), lambda: (0, ""))
        with patch.object(progressive, "monotonic", lambda: now):
            for now in range(1, 6):
                previews.update()
            self.assertEqual(sent, [1, 4])
            previews.flush()
            previews.flush()
            self.assertEqual(sent, [1, 4, 5])

    def test_focused_preview_bypasses_interval_including_completion(self):
        emit = Mock()
        priority = Mock(return_value=(0, ""))
        previews = progressive._Previews(emit, priority)
        with patch.object(progressive, "monotonic", return_value=1):
            previews.update()
            previews.update()
            emit.assert_called_once()
            previews.update(" · 优先处理第 2 层")
            priority.return_value = (2, "a:4")
            previews.update()  # Finished selection no longer has a progress suffix.
            previews.flush()
            self.assertEqual(emit.call_count, 3)

    def test_floor_wait_is_scoped_to_analysis_even_when_cancelled(self):
        for before, during in [(None, "1"), ("0", "1"), ("20", "20")]:
            with self.subTest(before=before), patch.dict(os.environ), \
                    patch.object(progressive.review, "read_json", return_value={}), \
                    patch.object(progressive.room_replay, "available", return_value=False):
                if before is None:
                    os.environ.pop("KMP_BLOCKTIME", None)
                else:
                    os.environ["KMP_BLOCKTIME"] = before

                def analyze(*args):
                    self.assertEqual(os.environ.get("KMP_BLOCKTIME"), during)
                    raise progressive.AnalysisCancelled()

                with patch.object(progressive, "_analyze", analyze), self.assertRaises(progressive.AnalysisCancelled):
                    progressive.analyze(Path("a.run"), None, None, None, None)
                self.assertEqual(os.environ.get("KMP_BLOCKTIME"), before)

    def test_workers_are_opt_in_and_bounded(self):
        with patch.dict(os.environ, clear=True):
            self.assertEqual(parallel.worker_count(40), 1)
            os.environ["SPIRE_REVIEW_WORKERS"] = "2"
            self.assertEqual(parallel.worker_count(1), 1)
            self.assertEqual(parallel.worker_count(2), 2)
            os.environ["SPIRE_REVIEW_WORKERS"] = "99"
            with self.assertRaises(ValueError):
                parallel.worker_count(40)

    def test_whole_floors_are_prioritized_and_reload_sessions_are_distinct(self):
        groups, rows = _fixtures()
        ordered = parallel.choices_first(groups, rows)
        self.assertEqual(list(ordered), [(2, Path("b")), (2, Path("a")), (1, Path("a"))])
        self.assertEqual(parallel._next(ordered, 2, "a:4"), (2, Path("a")))
        self.assertEqual(parallel._next(ordered, 1, "a:2"), (1, Path("a")))
        for key in groups:
            self.assertIs(groups[key], ordered[key])

    def test_spawn_roundtrip_retains_input_order_and_finalizes_all_sources(self):
        groups, rows = _fixtures()
        finished, errors, order = set(), [], list(rows)
        with patch.object(parallel, "worker_initializer", _fake_dependencies):
            parallel.distribute(2, groups, rows, finished, errors, _config(), lambda: (2, "b:1"),
                                lambda _: None, lambda: None, lambda: None)
        self.assertEqual(order, list(rows))
        self.assertEqual(finished, set(order))
        self.assertEqual(errors, ["a-1", "a-2", "b-2"])
        self.assertTrue(all(row["pwin"] == row["serial"] / 100 for row in rows.values()))
        self.assertTrue(all(row["estimates"] == [{"win": .77}] for row in rows.values()))

    def test_cancel_joins_children_before_propagating(self):
        groups, rows = _fixtures()
        before = set(mp.active_children())

        def cancel_preview():
            raise progressive.AnalysisCancelled()

        with patch.object(parallel, "worker_initializer", _fake_dependencies), \
                self.assertRaises(progressive.AnalysisCancelled):
            parallel.distribute(2, groups, rows, set(), [], _config(), lambda: (2, "b:1"),
                                lambda _: None, cancel_preview, lambda: None)
        self.assertFalse(set(mp.active_children()) - before)

    def test_reject_partial_or_wrong_session_results(self):
        groups, rows = _fixtures()
        key = next(iter(groups))
        expected = {"a:1", "a:2", "a:3"}
        for updates in ({"a:1": rows["a:1"]}, {k: dict(rows[k], session="b") for k in expected}):
            with self.assertRaises(RuntimeError):
                parallel._merge(key, expected, ("done", updates, set(), []), rows, set())

    def test_cancel_closes_replay_and_preserves_backend_threads(self):
        engine = Mock()
        engine.client.failed = False
        pipe = Mock()
        pipe.poll.return_value = True
        pipe.recv.return_value = next(iter(_fixtures()[0].items()))
        stop = Mock()
        stop.is_set.return_value = False
        torch = Mock()
        torch.get_num_threads.return_value = 4
        config = (*_config()[:6], {"seed": "sample"}, Path("replay"), True)
        with patch.dict(sys.modules, {"torch": torch}), patch.object(os, "cpu_count", return_value=4), \
                patch.object(parallel.review, "RecordingBackend"), patch.object(parallel.review, "SpireNetBackend"), \
                patch.object(parallel.room_replay, "RoomReplay", return_value=engine) as replay, \
                patch.object(progressive, "refine", side_effect=progressive.AnalysisCancelled):
            with self.assertRaises(progressive.AnalysisCancelled):
                parallel._serve(pipe, stop, None, [], 2, config, None)
        replay.assert_called_once_with({"seed": "sample"}, Path("replay"), True)
        torch.set_num_threads.assert_not_called()
        engine.close.assert_called_once()
        pipe.send.assert_not_called()

    def test_abnormal_worker_exit_refuses_a_completed_result(self):
        stop, pipe, process = Mock(), Mock(), Mock()
        process.exitcode = 1
        process.is_alive.return_value = False
        pipe.recv.side_effect = EOFError
        with patch.object(parallel, "wait", return_value=[pipe]), self.assertRaises(RuntimeError):
            parallel._shutdown({pipe: process}, stop)
        stop.set.assert_called_once()
        pipe.close.assert_called_once()
        process.join.assert_called_once()

    def test_refinement_keeps_tracker_order_and_terminal_generator_values(self):
        groups, _ = _fixtures()
        rows, finished, trackers = {}, set(), []
        backend = SimpleNamespace(engine=SimpleNamespace(games={}))

        def compare():
            yield
            return [{"win": .77}]

        def scan(folder, entries, *args, tracker, **kwargs):
            trackers.append(tracker)
            backend.engine.games[tracker] = object()
            for _, serial, *_ in entries:
                key = f"{folder.name}:{serial}"
                yield {"id": key, "floor": 1, "serial": serial}, [(key, "estimates", compare())]

        with patch.object(progressive.review, "scan_frames", scan):
            progressive.refine(groups, rows, finished, [], backend, {}, "", None, None, None, {},
                               lambda: (0, ""), lambda *_: None, lambda: None)
        self.assertEqual(trackers, ["a:floor:1", "a:floor:2", "b:floor:2"])
        self.assertFalse(backend.engine.games)
        self.assertEqual(set(rows), finished)
        self.assertEqual([r["serial"] for r in rows.values()], [1, 2, 3, 4, 5, 1])
        self.assertTrue(all(r["estimates"] == [{"win": .77}] for r in rows.values()))


if __name__ == "__main__":
    unittest.main()
