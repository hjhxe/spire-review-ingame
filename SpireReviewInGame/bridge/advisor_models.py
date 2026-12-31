"""Read-only model discovery for both generations of the local reviewer."""
from __future__ import annotations

from functools import lru_cache
import hashlib
import json
import os
from pathlib import Path
import sys


def directories(mod: Path, default: Path) -> tuple[Path, ...]:
    """Mirror SpireAdvisor 1.9 ManagedServer.CandidateModelsDirs, in scan order."""
    if mod is None:
        raise RuntimeError("缺少已安装的 SpireAdvisor。")
    live = os.environ.get("SPIRE_REVIEW_MODEL_DIRS")
    if live:
        # Game launches (including Windows spawn) inherit the exact directories
        # used for recording, independent of their own working directory.
        paths = json.loads(live)
        if not isinstance(paths, list) or not paths or not all(isinstance(p, str) and Path(p).is_absolute()
                                                               for p in paths):
            raise RuntimeError("游戏传入的 Advisor 模型目录无效。")
        return tuple(dict.fromkeys(map(Path, paths)))

    # Standalone CLI and offline tests reconstruct the same list from disk.
    game = mod.parent.parent
    data = os.environ.get("SPIRE_ADVISOR_LOG_DIR")
    if data:
        default = game / data / "models"
    config = mod / "SpireAdvisor.config.json"
    if not config.is_file() and "/workshop/content/2868840/" in mod.as_posix().lower():
        config = default.parent / config.name
    try:
        config_data = json.loads(config.read_text(encoding="utf-8-sig"))
        setting = config_data.get("models_dir") if isinstance(config_data, dict) else None
    except (OSError, ValueError):
        setting = None  # Advisor uses the default configuration on a failed load.
    # The game resolves relative settings from its own working directory, not bridge/.
    configured = game / setting.strip() if isinstance(setting, str) and setting.strip() else default
    roots = (mod, mod.parent, game)
    server = next((p for p in roots if (p / "server/advisor_server.py").is_file()), mod)
    paths = (configured, mod / "models", server / "models", mod.parent / "models", game / "models")
    return tuple(dict.fromkeys(Path(os.path.abspath(p)) for p in paths))


def _usable(path: Path) -> bool:
    try:
        if not path.is_file() or not path.stat().st_size:
            return False
        with path.open("rb"):
            return True
    except OSError:
        return False


def discover(mod: Path, default: Path) -> dict[str, Path]:
    dirs = directories(mod, default)
    existing = []
    primary = None
    excluded = []
    for folder in dirs:
        if not folder.is_dir():
            continue
        existing.append(folder)
        for path in folder.glob("*.pt"):
            if not _usable(path):
                excluded.append(path)
            elif primary is None:
                primary = folder
    if primary is None:
        raise RuntimeError("没有找到 SpireNet 的 .pt 权重。已检查 " + "、".join(map(str, dirs)))
    server = str(mod / "server")
    if server not in sys.path:
        sys.path.insert(0, server)
    from infer import discover_character_ckpts
    # Only standard single-player runs are supported. Advisor handles mode fallback,
    # metadata, natural sorting and equal-name tie breaking across directories.
    return discover_character_ckpts(primary, extra_models_dirs=[d for d in existing if d != primary],
                                    exclude=excluded)


def choose(checkpoints: dict[str, Path], character: str) -> Path:
    if not character:
        raise RuntimeError("无法识别对局角色。")
    if character not in checkpoints:
        raise RuntimeError(f"缺少角色 {character} 对应的 SpireNet 模型权重。")
    return checkpoints[character]


@lru_cache(maxsize=16)
def _digest(path, modified, size):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def weight_hash(path: Path) -> str:
    stat = path.stat()
    return _digest(path, stat.st_mtime_ns, stat.st_size)


def load(ckpt: Path, vocab: Path):
    from infer import AdvisorEngine
    # Pin the official selection for this calculation. A later hot-scan must not
    # switch the engine to a different file after we computed the cache identity.
    engine = AdvisorEngine(ckpt, device="cpu", vocab_dir=vocab, selection_mode="manual")
    if engine.model.ckpt_path.resolve() != ckpt.resolve():
        raise RuntimeError("实际加载的模型与选定的权重不一致。")
    return engine


class SpireNetBackend:
    def __init__(self, mod, models):
        self.checkpoints = discover(mod, models)
        import decision_results
        import review
        from spire.proto import parse_frame
        from spire import schema
        import torch

        self.live = decision_results.Results(review.OUTPUT)
        self.parse = parse_frame
        self.schema = schema
        self.mod = mod
        self.engine = None
        torch.set_num_threads(min(4, max(1, (os.cpu_count() or 2) // 2)))

    def decode(self, data):
        return self.parse(data)

    def prepare(self, expected):
        ckpt = choose(self.checkpoints, expected)
        if self.engine is None or self.engine.model.ckpt_path != ckpt:
            digest = weight_hash(ckpt)
            engine = load(ckpt, self.mod / "vocab")
            if weight_hash(ckpt) != digest:
                raise RuntimeError("模型加载期间权重已更改，请重新分析。")
            self.engine = engine
            self.model_hash = digest
        return self.engine

    def recorded_result(self, folder, frame, tracker, serial, previous, automatic, expected):
        import decision_results
        engine = self.prepare(expected)
        checkpoint = engine.model.ckpt_path
        if engine.model.effective_character != expected or weight_hash(checkpoint) != self.model_hash:
            return None
        result = self.live.lookup(folder.name, serial, frame, automatic, checkpoint)
        if result and decision_results.observe(engine, tracker, frame, previous, automatic, result, self.schema):
            return dict(result, model_hash=self.model_hash)
        return None

    def evaluate(self, frame, payload, session, serial, previous, automatic, expected):
        self.prepare(expected)
        result = self.engine.infer(
            req_id=serial, game=session, frame_bytes=payload, prev_action=previous, peek=automatic,
        )
        if not result.get("ok") or result.get("character_mismatch"):
            return {"notes": result.get("error") or "模型角色与局面不符"}
        return dict(result, model_hash=self.model_hash)

    def vocab(self):
        return self.engine.model.vocab if self.engine is not None else None
