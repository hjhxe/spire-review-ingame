"""Exercise optional AIow discovery and both combat transports without running a model."""
import base64
import hashlib
import io
import json
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "SpireReviewInGame/bridge"))
import aiow
import combat_diff
import combat_replay
import review


class DiscoveryTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.object(sys, "path", list(sys.path)))
        apps = Path(self.enterContext(tempfile.TemporaryDirectory())) / "游戏 目录/steamapps"
        self.mod = apps / "common/Slay the Spire 2/mods/SpireAdvisor"
        self.local = self.mod.parent / "AIow"
        self.workshop = apps / aiow.WORKSHOP
        self.enterContext(patch.object(aiow, "DLL_SHA256", hashlib.sha256(b"fixture").hexdigest()))

    @staticmethod
    def install(folder):
        for name in ("AIow.dll", "models/silent.safetensors", "models/silent.calib", *aiow.CATALOG):
            path = folder / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(b"fixture")

    def test_workshop_and_local_install_share_identity_only_for_identical_contents(self):
        self.install(self.workshop)
        first = aiow.discover(self.mod, "SILENT")
        self.assertEqual(first.root, self.workshop)
        self.assertEqual(first.aiow_config["dir"], str(self.workshop))
        self.assertEqual(first.aiow_config["character"], "silent")
        self.assertEqual(len(first.aiow_config["hashes"]), 7)
        self.install(self.local)
        local = aiow.discover(self.mod, "SILENT")
        self.assertEqual(local.root, self.local)
        self.assertEqual(first.model_hash, local.model_hash)
        for name in ("models/silent.safetensors", "models/silent.calib", *aiow.CATALOG):
            with self.subTest(name=name):
                (self.local / name).write_bytes(b"changed")
                other = aiow.discover(self.mod, "SILENT")
                self.assertNotEqual(local.model_hash, other.model_hash)
                local = other

    def test_missing_install_unverified_dll_unknown_role_and_missing_weights(self):
        with self.assertRaisesRegex(RuntimeError, "未找到"):
            aiow.discover(self.mod, "SILENT")
        self.assertFalse(self.local.exists() or self.workshop.exists())
        self.install(self.local)
        for role in ("../SILENT", "", "UNSUPPORTED"):
            with self.assertRaisesRegex(RuntimeError, "角色"):
                aiow.discover(self.mod, role)
        with self.assertRaisesRegex(RuntimeError, "regent.safetensors"):
            aiow.discover(self.mod, "REGENT")
        (self.local / "models/silent.calib").write_bytes(b"")
        with self.assertRaisesRegex(RuntimeError, "silent.calib"):
            aiow.discover(self.mod, "SILENT")
        (self.local / "AIow.dll").write_bytes(b"new version")
        with self.assertRaisesRegex(RuntimeError, "仅支持原版"):
            aiow.discover(self.mod, "SILENT")


def recommendation():
    # The host offers a third row not used by AIow, such as discarding a potion.
    return dict(action=2, pwin=0, actions=[dict(row=2, prob=.8), dict(row=0, prob=.2)])


class ReplyTests(unittest.TestCase):
    def test_zero_win_probability_and_near_tie_are_supported(self):
        reply = recommendation()
        self.assertIs(aiow.validate_reply(reply, 3), reply)
        reply["actions"] = [dict(row=0, prob=.50002), dict(row=2, prob=.49998)]
        self.assertIs(aiow.validate_reply(reply, 3), reply)

    def test_malformed_recommendations_are_not_replaced_by_action_zero(self):
        for fields in (
            dict(action=True), dict(action=0), dict(action=1), dict(action=3),
            dict(pwin=None), dict(pwin=False), dict(pwin=1.1), dict(pwin=float("nan")),
            dict(actions=[]), dict(actions=[dict(row=2, prob=.5)]),
            dict(actions=[dict(row=2, prob=1), dict(row=2, prob=0)]),
            dict(actions=[dict(row=2, prob=1), dict(row=3, prob=0)]),
            dict(actions=[dict(row=2, prob=float("inf"))]),
            dict(actions=[dict(row=2, prob=1, banned=True)]),
        ):
            with self.subTest(fields=fields), self.assertRaises(ValueError):
                aiow.validate_reply(dict(recommendation(), **fields), 3)


class TransportTests(unittest.TestCase):
    def setUp(self):
        self.config = {"dir": "test", "character": "silent", "hashes": {}}
        self.engine = Mock()
        self.raw = b"h" * 64 + b"observation"
        self.decision = dict(step=0, turn=1, frame=base64.b64encode(self.raw).decode(), aiow=recommendation())
        self.result = dict(ok=True, modelSteps=1, turns=[dict(turn=1, actions=[dict(row=2, pwin=0)])])
        proto = SimpleNamespace(parse_frame=lambda raw: SimpleNamespace(n_actions=3, step_id=0))
        self.enterContext(patch.dict(sys.modules, {"spire": SimpleNamespace(schema=None), "spire.proto": proto}))
        self.enterContext(patch.object(review, "search_game", return_value=None))
        self.enterContext(patch.object(combat_replay, "attach_step_context"))
        self.enterContext(patch.object(combat_diff, "model_recommendations", return_value=[]))

    def clients(self, result, *decisions):
        args = ("dotnet", "host.dll", "game", "vocab")
        direct = combat_replay.CombatReplayClient(*args)
        stream = io.StringIO()
        events = "".join("@combat-decision " + json.dumps(d) + "\n" for d in decisions)
        direct.proc = SimpleNamespace(stdin=stream, stdout=io.StringIO(events + "@combat-replay " + json.dumps(result) + "\n"))
        yield direct, lambda: list(map(json.loads, stream.getvalue().splitlines()))
        if sys.platform == "win32":
            import combat_desktop
            desktop = combat_desktop.DesktopCombatReplayClient(*args)
            desktop.pipe = Mock()
            desktop.ready = True
            desktop.pipe.receive.side_effect = [
                *(dict(event="decision", data=d) for d in decisions), dict(event="done", data=result)]
            yield desktop, lambda: [call.args[0].get("req", call.args[0]) for call in desktop.pipe.send.call_args_list]

    def test_baseline_requires_host_support_only_when_selected(self):
        for client, messages in self.clients(dict(ok=True, stepFrames=[dict(aiow=recommendation())])):
            client.run_baseline("save", [], aiow_config=self.config)
            self.assertTrue(messages()[0]["captureFrames"])
            self.assertEqual(messages()[0]["aiow"], self.config)
        for client, messages in self.clients(dict(ok=True, stepFrames=[{}])):
            with self.assertRaisesRegex(RuntimeError, "请更新"):
                client.run_baseline("save", [], aiow_config=self.config)
        for client, messages in self.clients(dict(ok=True)):
            client.run_baseline("save", [])
            self.assertNotIn("aiow", messages()[0])
            self.assertFalse(messages()[0]["captureFrames"])

    def test_single_player_error_keeps_the_replay_on_both_transports(self):
        for steps in ([dict(aiowError="编码失败")], [dict(aiow=recommendation()), {}, dict(aiowError="本手失败")]):
            result = dict(ok=True, stepFrames=steps)
            for client, _ in self.clients(result):
                actual, _ = client.run_baseline("save", [], aiow_config=self.config)
                self.assertEqual(actual, result)

    def test_takeover_returns_digest_and_never_calls_advisor(self):
        with patch.object(combat_replay, "install_context") as install:
            for client, messages in self.clients(self.result, self.decision):
                result, _ = client.run_takeover("save", [], self.engine, aiow_config=self.config)
                req, reply = messages()
                self.assertEqual(req["aiow"], self.config)
                self.assertEqual(reply, dict(action=2, pwin=0, prob=.8))
                self.assertEqual(result["aiowOpeningDigest"], hashlib.sha256(self.raw[64:]).hexdigest().upper())
                self.assertEqual(result["aiowObservedSteps"], 1)
            install.assert_not_called()
        self.engine.infer.assert_not_called()

    def test_bad_decision_is_cancelled_without_a_fallback_action(self):
        for decision in (dict(self.decision, aiow=None), dict(self.decision, step=5)):
            for client, messages in self.clients(dict(ok=False), decision):
                with self.assertRaisesRegex((RuntimeError, ValueError), "AIow"):
                    client.run_takeover("save", [], self.engine, aiow_config=self.config)
                self.assertEqual(messages()[1:], [{"cancel": True}])
        self.engine.infer.assert_not_called()

    def test_no_config_keeps_spirenet_path_and_prior_action(self):
        self.engine.infer.return_value = recommendation()
        for client, messages in self.clients(self.result, self.decision):
            with patch.object(combat_replay, "install_context", return_value=5):
                result, _ = client.run_takeover("save", [], self.engine)
            self.assertNotIn("aiow", messages()[0])
            self.assertNotIn("aiowOpeningDigest", result)
            self.assertEqual(self.engine.infer.call_args.kwargs["prev_action"], 5)
            self.assertEqual(self.engine.infer.call_args.kwargs["req_id"], 1)


if __name__ == "__main__":
    unittest.main()
