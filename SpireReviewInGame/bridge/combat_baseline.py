"""Reuse only the player's native battle replay across review, AI and practice workers."""
from __future__ import annotations

from contextlib import suppress
import hashlib
import json
import os
from pathlib import Path
import uuid
import zlib

import review
import room_replay


def _path(client, save, attempt, options):
    # This is a deterministic simulation, independent of the model's weights or
    # the existence of an Advisor observation. Include the exact host inputs.
    if not attempt.get("begin") or not attempt.get("end"):
        return None
    host = client.spirehost_dll
    files = [*sorted(host.parent.glob("SpireHost*.dll")), client.game_dir / "sts2.dll",
             *sorted(client.vocab_dir.glob("*.json"))]
    versions = [(str(p), p.stat().st_size, p.stat().st_mtime_ns) for p in files]
    key = [room_replay.REVISION, versions, hashlib.sha256(Path(save).read_bytes()).hexdigest(),
           attempt["attempt"], attempt["begin"], attempt["end"], attempt["actions"], options]
    digest = hashlib.sha256(json.dumps(key, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
    return review.OUTPUT / "combat-cache" / "journal-0150" / "player" / (digest + ".z")


def _read(path):
    raw = path.read_bytes()
    if len(raw) < 33 or hashlib.sha256(path.stem.encode() + raw[32:]).digest() != raw[:32]:
        return None
    return json.loads(zlib.decompress(raw[32:]))


def _store(path, result):
    raw = zlib.compress(json.dumps(result, separators=(",", ":")).encode(), level=1)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix("." + uuid.uuid4().hex + ".tmp")
    try:
        tmp.write_bytes(hashlib.sha256(path.stem.encode() + raw).digest() + raw)
        os.replace(tmp, path)
    finally:
        with suppress(OSError):
            tmp.unlink(missing_ok=True)


def _complete(result, attempt):
    end = attempt.get("end") or {}
    return (isinstance(result, dict) and result.get("ok") and not result.get("abort")
            and result.get("combatStarted") and result.get("combatFinished") and not result.get("stepMismatches")
            and result.get("stepsRecorded") == result.get("stepsConsumed") == len(attempt["actions"])
            and type(end.get("won")) is bool and result.get("combatWon") is end["won"]
            and end.get("hp") is not None and (result.get("finalSnapshot") or {}).get("hp") == end["hp"]
            and result.get("stepFrames") and len(result["stepFrames"]) == result.get("hostSteps"))


def run(client, save, attempt, *, event_choice_keys, disabled_melted, flags=134216475, refresh=False):
    """Each consumer still checks the current ledger and outcome, including on a cache hit."""
    options = dict(event_choice_keys=event_choice_keys, disabled_melted=disabled_melted,
                   flags=flags, capture_frames=True)
    path = None
    with suppress(OSError, ValueError, TypeError, AttributeError, KeyError, zlib.error):
        path = _path(client, save, attempt, options)
        if path and not refresh and _complete(result := _read(path), attempt):
            return result, 0.0
    result, ms = client.run_baseline(save, attempt["actions"], **options)
    if path and _complete(result, attempt):
        with suppress(OSError, ValueError, TypeError, zlib.error):
            _store(path, result)
    return result, ms
