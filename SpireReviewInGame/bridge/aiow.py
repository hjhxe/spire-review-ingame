"""Discover the player's AIow files and check host-generated recommendations."""
from __future__ import annotations

from dataclasses import dataclass
from functools import cached_property
import hashlib
import json
import math
from pathlib import Path
import sys
from types import SimpleNamespace

import advisor_models
import review


VERSION = "0.1.1"
DLL_SHA256 = "748eb7293c704d5605e00510864dc043099d434498ec6b0de8f0fcfbb7d93d87"
WORKSHOP = Path("workshop/content/2868840/3856723951")
CATALOG = ("catalog/aliases.txt", "catalog/content_table.f16", "catalog/no_downside_relics.txt", "catalog/vocab.txt")
NO_REPLY = "重放引擎没有返回 AIow 的战斗推荐，请更新尖塔复盘及其重放引擎。"


@dataclass(frozen=True)
class Engine:
    root: Path
    advisor: Path
    name: str
    model_hash: str
    aiow_config: dict

    @cached_property
    def model(self):
        # Only the Review display frames use Advisor's vocabulary. AIow encodes
        # the live game objects in SpireHost with its own catalog and network.
        from spire.vocab import Vocab
        return SimpleNamespace(vocab=Vocab.load(self.advisor / "vocab/vocab.json"))


def _files(root, character):
    paths = ("AIow.dll", f"models/{character}.safetensors", f"models/{character}.calib", *CATALOG)
    hashes = {}
    for name in paths:
        path = root / name
        try:
            if not path.is_file() or not path.stat().st_size:
                raise RuntimeError(f"AIow 缺少文件或文件为空：{name}。")
            hashes[name] = advisor_models.weight_hash(path)
        except OSError as exc:
            raise RuntimeError(f"无法读取 AIow 文件：{name}。") from exc
        if name == "AIow.dll" and hashes[name] != DLL_SHA256:
            raise RuntimeError(f"当前仅支持原版 AIow {VERSION}，检测到不同的 AIow.dll。")
    return hashes


def model_name(role):
    return f"AIow {VERSION} · {role}"


def discover(mod: Path, role: str) -> Engine:
    """Prefer a local install, otherwise use the Steam library containing the game."""
    if mod is None:
        raise RuntimeError("AIow 复盘仍需要 SpireAdvisor 的录制与词表。")
    if role not in review.CHARACTERS:
        raise RuntimeError("AIow 不支持该对局角色。")
    mod = mod.absolute()
    game = mod.parent.parent
    roots = [mod.parent / "AIow"]
    if game.parent.name.lower() == "common" and game.parent.parent.name.lower() == "steamapps":
        roots.append(game.parent.parent / WORKSHOP)
    root = next((path for path in roots if (path / "AIow.dll").is_file()), None)
    if root is None:
        raise RuntimeError(f"未找到原版 AIow {VERSION}。请检查游戏的 mods/AIow 或 Steam 创意工坊安装。")
    character = role.lower()
    hashes = _files(root, character)
    config = dict(dir=str(root), character=character, hashes=hashes)
    digest = hashlib.sha256(json.dumps(hashes, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
    server = str(mod / "server")
    if server not in sys.path:
        sys.path.insert(0, server)
    return Engine(root, mod, model_name(role), digest, config)


def valid_probability(value):
    return type(value) in (float, int) and 0 <= value <= 1


def validate_reply(reply, n_actions):
    """Validate against Review's legal rows before issuing any game action."""
    if reply is None:
        raise RuntimeError(NO_REPLY)
    if not isinstance(reply, dict) or not valid_probability(reply.get("pwin")):
        raise ValueError("AIow 未返回有效的预计通关率。")
    chosen = reply.get("action")
    actions = reply.get("actions")
    if type(chosen) is not int or not isinstance(actions, list) or not actions:
        raise ValueError("AIow 未返回有效的推荐操作。")
    weights = {}
    for item in actions:
        if not isinstance(item, dict):
            raise ValueError("AIow 候选操作格式无效。")
        row = item.get("row")
        if (type(row) is not int or not 0 <= row < n_actions or row in weights
                or not valid_probability(item.get("prob")) or item.get("banned")):
            raise ValueError("AIow 候选操作或推荐权重与当前局面不符。")
        weights[row] = item["prob"]
    # The original model uses the first logit within 1e-4 of the maximum.
    if (chosen not in weights or weights[chosen] < max(weights.values()) * 0.99989
            or not math.isclose(math.fsum(weights.values()), 1, abs_tol=1e-5)):
        raise ValueError("AIow 推荐操作与候选权重不符。")
    return reply
