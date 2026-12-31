"""Local-only notes about Advisor observations. Never part of a report or a replay decision."""
from __future__ import annotations

from datetime import datetime
import hashlib
import json
import re

import review


def log_path(root, start, seed):
    # Seeds can be supplied by the player. Never let one supply a path.
    if type(start) is not int or start <= 0 or not isinstance(seed, str) or not seed:
        return None
    name = seed if re.fullmatch(r"[A-Z0-9_-]{1,64}", seed) else hashlib.sha256(seed.encode()).hexdigest()[:16]
    return root / "diagnostics" / "replay" / f"{start}-{name}.jsonl"


def record(attempt, stage, seqs, reason, result, *, serial=None, detail=None):
    """One line per distinct finding, including when reviewing the same battle again."""
    try:
        begin = attempt.get("begin") or {}
        path = log_path(review.OUTPUT, begin.get("start"), begin.get("seed"))
        if path is None:
            return
        actions = attempt.get("actions") or []
        seqs = [n for n in seqs if type(n) is int and 1 <= n <= len(actions)]
        action = actions[seqs[0] - 1] if seqs else {}
        entry = dict(环节=stage, 楼层=attempt.get("floor"), 回合=action.get("round"), 操作序号=seqs,
                     快照=serial if serial is not None else action.get("serial"), 原因=reason, 处理=result)
        if detail:
            entry["差异"] = detail
        data = json.dumps(entry, ensure_ascii=False, separators=(",", ":"))
        key = hashlib.sha256(data.encode()).hexdigest()[:24]
        path.parent.mkdir(parents=True, exist_ok=True)
        # The battle worker and review can run concurrently. Append a complete line
        # instead of rewriting the other worker's file or exposing a failure to the UI.
        with path.open("a+b") as stream:
            stream.seek(0)
            marker = f'"key":"{key}"'.encode()
            if any(marker in line for line in stream):
                return
            stamp = datetime.now().astimezone().isoformat(timespec="seconds")
            line = json.dumps(dict(时间=stamp, **entry, key=key), ensure_ascii=False, separators=(",", ":"))
            stream.write((line + "\n").encode("utf8"))
    except Exception:
        # Logging is optional even on a read-only or full drive.
        pass


def describe(host, recorded, decoder):
    """Only small, public differences. Never record a full frame or a filesystem path."""
    try:
        s = decoder.schema
        real = decoder.decode(recorded)
        if host.kind != real.kind:
            return f"画面种类不同（实战 {int(real.kind)}，重放 {int(host.kind)}）"
        if host.kind == s.Kind.CARD_SELECT:
            count = s.G.SEL_COUNT
            if host.gvals[count] != real.gvals[count]:
                return f"选牌阶段不同（实战已选 {real.gvals[count]} 张，重放已选 {host.gvals[count]} 张）"
        live, replay = real.table(s.Table.RELICS), host.table(s.Table.RELICS)
        col = s.RelicCol
        if live.shape == replay.shape:
            diffs = []
            for a, b in zip(live, replay):
                if a[col.RELIC_ID] == b[col.RELIC_ID] and a[col.COUNTER] != b[col.COUNTER]:
                    name = decoder.vocab().name("relic", int(a[col.RELIC_ID]))
                    name = review.model_title(review.game_choice_titles(decoder.mod.parent.parent), "relic", name)
                    diffs.append(f"{name} 计数（实战 {a[col.COUNTER]}，重放 {b[col.COUNTER]}）")
            if diffs:
                return "、".join(diffs)
    except Exception:
        pass
    return "局面数据不同"
