"""Test Advisor's real discovery code without loading a checkpoint or changing game files."""
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
from unittest import TestCase, main, skipUnless
from unittest.mock import patch

BRIDGE = Path(__file__).resolve().parents[1] / "SpireReviewInGame/bridge"
sys.path.insert(0, str(BRIDGE))
import advisor_models as models
import bridge
import review

ADVISOR = review.search_game()


class ModelPathsTest(TestCase):
    def setUp(self):
        self.enterContext(patch.dict(os.environ, SPIRE_ADVISOR_LOG_DIR="", SPIRE_REVIEW_MODEL_DIRS=""))
        self.home = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.game = self.home / "游戏 目录"
        self.mod = self.game / "mods/SpireAdvisor"
        self.mod.mkdir(parents=True)
        self.default = self.home / "SpireAdvisor/models"
        self.config = self.mod / "SpireAdvisor.config.json"
        self.standard = (self.mod / "models", self.game / "mods/models", self.game / "models")

    @staticmethod
    def weight(folder, name, content=b"fixture"):
        folder.mkdir(parents=True, exist_ok=True)
        result = folder / name
        result.write_bytes(content)
        return result

    def test_default_configured_relative_dedup_and_invalid_config(self):
        def paths():
            return models.directories(self.mod, self.default)

        self.assertEqual(paths(), (self.default, *self.standard))
        for setting, expected in (("独立 模型", self.game / "独立 模型"),
                                  (str(self.home / "独立"), self.home / "独立")):
            self.config.write_text(json.dumps({"models_dir": " " + setting + " "}), encoding="utf-8-sig")
            self.assertEqual(paths(), (expected, *self.standard))
        self.config.write_text('{"models_dir":"mods/SpireAdvisor/models"}')
        self.assertEqual(paths(), self.standard)
        self.config.write_text("{bad")
        self.assertEqual(paths(), (self.default, *self.standard))
        os.environ["SPIRE_ADVISOR_LOG_DIR"] = str(self.home / "data")
        self.assertEqual(paths()[0], self.home / "data/models")
        self.assertFalse(any(p.exists() for p in paths()))

    def test_running_game_paths_survive_working_directory_or_config_changes(self):
        live = (self.home / "本次启动", *self.standard)
        os.environ["SPIRE_REVIEW_MODEL_DIRS"] = json.dumps(list(map(str, live)))
        self.config.write_text('{"models_dir":"other"}')
        self.assertEqual(models.directories(self.mod, self.default), live)
        os.environ["SPIRE_REVIEW_MODEL_DIRS"] = '["relative"]'
        with self.assertRaisesRegex(RuntimeError, "目录无效"):
            models.directories(self.mod, self.default)

    def test_server_parent_precedes_other_fallbacks(self):
        self.weight(self.game / "server", "advisor_server.py")
        self.assertEqual(models.directories(self.mod, self.default),
                         (self.default, self.standard[0], self.standard[2], self.standard[1]))

    def test_empty_nested_and_missing_role(self):
        self.weight(self.default / "nested", "REGENT-5.pt")
        self.weight(self.default, "REGENT-6.pt", b"")
        with self.assertRaisesRegex(RuntimeError, "没有找到 SpireNet"):
            models.discover(self.mod, self.default)
        with self.assertRaisesRegex(RuntimeError, "REGENT"):
            models.choose({"SILENT": self.default / "SILENT-1.pt"}, "REGENT")

    @skipUnless(ADVISOR, "Requires SpireAdvisor 1.9")
    def test_official_order_modes_role_selection_and_cache_hash(self):
        self.enterContext(patch.object(sys, "path", [str(ADVISOR / "server"), *sys.path]))
        from infer import discover_character_ckpts
        self.config.write_text(json.dumps({"models_dir": "自定义"}), encoding="utf-8")
        custom = self.game / "自定义"
        self.weight(self.default, "REGENT-v999.pt")  # replaced by the explicit configuration
        self.weight(custom, "REGENT-v2.pt")
        self.weight(custom, "REGENT-dread-v900.pt")
        self.weight(custom, "IRONCLAD-v3.pt")
        self.weight(self.standard[0], "SILENT-v2.pt")
        self.weight(self.standard[1], "DEFECT-v2.pt")
        self.weight(self.standard[2], "NECROBINDER-v2.pt")
        self.weight(self.standard[1], "FOOL-v2.pt")
        target = self.weight(self.standard[2], "REGENT-v10.pt", b"selected")
        self.weight(custom, target.name, b"same name but different file")
        selected = discover_character_ckpts(custom, extra_models_dirs=self.standard)
        self.assertEqual(selected["REGENT"], target)
        self.assertEqual(set(selected), set(review.CHARACTERS))
        self.assertEqual(models.discover(self.mod, self.default), selected)
        self.weight(self.standard[1], "REGENT-v20.pt", b"")
        with patch.object(review, "search_game", return_value=self.mod), \
                patch.object(review, "ADVISOR", self.default.parent):
            backend = review.SpireNetBackend(self.mod, self.default)
            self.assertEqual(backend.checkpoints, selected)
            run = dict(players=[dict(character="CHARACTER.REGENT")])
            def combat():
                return bridge._resolve_model_ckpt(run)
            self.assertEqual(combat(), (target, target.stem, hashlib.sha256(b"selected").hexdigest()))
            target.write_bytes(b"new bytes")
            self.assertEqual(combat()[2], hashlib.sha256(b"new bytes").hexdigest())
            newer = self.weight(self.standard[0], "REGENT-v11.pt")
            self.assertEqual(combat()[0], newer)
            self.assertEqual(backend.checkpoints["REGENT"], target)

    def test_concurrent_workers_must_agree_on_weights(self):
        rows = [dict(floor=1, model="REGENT", model_hash=d) for d in ("first", "second")]
        with patch.object(review, "review_path", return_value=(rows, [])):
            with self.assertRaisesRegex(RuntimeError, "模型权重发生变化"):
                review.assemble_report({}, self.home / "test.run", [], [], rows, [], combat_log={})

    def test_frozen_analyzer_uses_shared_backend_at_spawn(self):
        # The real Windows child re-runs the bridge with the parent's search path.
        script = """
import runpy, sys, recording_source
sys.path.insert(0, str(recording_source.frozen_path()))
entry = runpy.run_path('bridge.py', run_name='__mp_main__')
import review, advisor_models
assert review.HERE == recording_source.frozen_path()
assert review.SpireNetBackend is advisor_models.SpireNetBackend
assert entry['combat_replay'].__file__.startswith(str(review.HERE))
"""
        subprocess.run([sys.executable, "-B", "-c", script], cwd=BRIDGE, check=True, timeout=20)


if __name__ == "__main__":
    main()
