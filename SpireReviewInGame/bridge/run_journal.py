"""Select the committed path before looking at any Advisor observations.

A save stores a cursor in the stream where the game serialized it. The file
writer can finish later. Loading that save never retains subsequent events.
"""
from collections import defaultdict
import hashlib
import json
from pathlib import Path
import re


SCHEMA = 1
_KEY = re.compile(r"[A-Za-z0-9_-]{1,96}")
_HASH = re.compile(r"[A-Fa-f0-9]{64}")


class JournalError(ValueError):
    pass


def positive(n):
    return type(n) is int and n > 0


def valid_hash(value):
    return isinstance(value, str) and bool(_HASH.fullmatch(value))


def identity(event):
    return f"{event['stream']}/{event['seq']}"


def reference(event):
    return event.get("session", ""), event.get("serial", 0)


def recorded_runs(root):
    """Index launch markers once for the history list. Validate the entire path at review time."""
    found = set()
    try:
        with (Path(root) / "run-journal.jsonl").open("rb") as stream:
            for line in stream:
                if not re.search(rb'"type"\s*:\s*"start"', line):
                    continue
                try:
                    event = json.loads(line)
                    if event["schema"] == SCHEMA and event["type"] == "start":
                        found.add((event["seed"], event["start"]))
                except (TypeError, ValueError, KeyError):
                    continue
    except OSError:
        pass
    return found


def load(root, run):
    path = Path(root) / "run-journal.jsonl"
    seed, start = run.get("seed"), run.get("start_time")
    if not seed or not positive(start):
        raise JournalError("缺少本局标识，无法核实操作日志。")
    records = []
    stamp = str(start).encode()
    try:
        with path.open("rb") as f:
            for line in f:
                if stamp not in line:
                    continue
                try:
                    event = json.loads(line)
                except (ValueError, RecursionError):
                    # Do not let a truncated line for this run disappear.
                    raise JournalError("本局操作日志有损坏的记录。") from None
                if isinstance(event, dict) and event.get("seed") == seed and event.get("start") == start:
                    records.append(event)
    except FileNotFoundError:
        pass
    except OSError as error:
        raise JournalError(f"读取操作日志失败（{error}）。") from error
    if not records:
        raise JournalError("本局缺少 0.15 的操作日志，当前版本无法复盘。")
    plan = Journal(records, root)
    if plan.events[-1]["type"] != "end" or plan.events[-1].get("won") is not bool(run.get("win")):
        raise JournalError("本局缺少一致的结束记录，当前版本无法确认最终分支。")
    return plan


class Journal:
    def __init__(self, records, root):
        self.root = Path(root)
        self.reloads = []
        self.discarded = 0
        self.events = self._lineage(records)
        self.frames = {}
        self.actions = []
        self.victory = None
        self.after_victory = 0
        self.attempts = defaultdict(list)
        self.saves = []
        self.warnings = []
        self.order = {}
        self.unsafe = set()
        ids = set()
        self.combat_frames = set()
        combat_floor = None
        for i, event in enumerate(self.events):
            event["_order"] = i
            kind = event["type"]
            if kind == "frame":
                session, serial = key = reference(event)
                if (not isinstance(session, str) or not _KEY.fullmatch(session) or not positive(serial)
                        or not valid_hash(event.get("sha")) or key in self.frames):
                    raise JournalError("主线中存在重复或无法核对的观测编号。")
                self.frames[key] = event
                self.order[key] = i
                if (event.get("kind") == "COMBAT" or
                        (event.get("kind") == "CARDSELECT" and combat_floor == event.get("floor"))):
                    self.combat_frames.add(key)
            elif kind == "action":
                action_id = event.get("id")
                if type(event.get("act")) is not int or event["act"] < 0:
                    raise JournalError("主线动作缺少有效章节。")
                if (not positive(action_id) or (event["stream"], action_id) in ids
                        or not positive(event.get("floor")) or not isinstance(event.get("data"), dict)
                        or not isinstance(event.get("kind"), str) or not isinstance(event.get("verb"), str)):
                    raise JournalError("操作日志缺少有效的提交序号、楼层或目标。")
                cursor = event.get("capturedThrough")
                if not positive(cursor) or cursor >= event["seq"]:
                    raise JournalError("操作缺少提交前的位置。")
                event["_capture"] = i - event["seq"] + cursor
                ids.add((event["stream"], action_id))
                self.actions.append(event)
            elif kind == "combat_begin":
                if not event.get("attempt") or not positive(event.get("floor")):
                    raise JournalError("战斗尝试标识缺失。")
                self.attempts[event["floor"]].append(event["attempt"])
                self.order["combat_begin", event["attempt"]] = i
                combat_floor = event["floor"]
            elif kind == "combat_end":
                combat_floor = None
            elif kind in ("load", "save"):
                if kind == "load":
                    combat_floor = None
                self.saves.append(event)
            elif kind == "gap":
                floor = event.get("floor") or 0
                self.unsafe.add((event["stream"], floor))
                self.warn(f"第 {floor} 层操作记录不完整，{str(event.get('reason') or '无法验证操作顺序')[:120]}。")
        # Async child choices can settle before their parent. id is allocated
        # when the operation starts. seq orders persistence and save cursors.
        streams = {e["stream"]: e["_order"] for e in self.events if e["type"] in ("start", "load")}
        self.actions.sort(key=lambda a: (streams[a["stream"]], a["id"]))
        self.bindings = {}
        self.missing = {}
        self.restored = set()
        self.conflicts = set()
        self.blocked = {}
        self.sources = {}
        self.children = {}
        self.settlements = {}
        self.synthetic = {}
        self._verified = {}

    def warn(self, message):
        if message not in self.warnings:
            self.warnings.append(message)

    def _verified_rewrite(self, previous, event):
        """Older recorders archived the game's reload write without a save cursor."""
        from room_replay import ENGINE, archive_for, reload_hash

        first = previous[0]
        if (first["type"] != "load" or "tracksReloadWrites" in first
                or any(e["type"] in ("save", "gap", "end") for e in previous)
                or any(first.get(k) != event.get(k) for k in ("seed", "start", "act", "floor"))):
            return False
        folder = archive_for(dict(seed=event["seed"], start_time=event["start"]), root=self.root)
        if not folder:
            return False

        def archived(digest):
            for path in folder.glob(f"*-{digest[:24]}.save"):
                payload = path.read_bytes()
                if hashlib.sha256(payload).hexdigest().upper() == digest:
                    return payload
            return None

        try:
            source = archived(first["checkpoint"].upper())
            target = event["checkpoint"].upper()
            if not source or not archived(target):
                return False
            saved = json.loads(source)
            if (saved["start_time"] != event["start"] or saved["rng"]["seed"] != event["seed"]
                    or saved["current_act_index"] != event["act"] or len(saved["players"]) != 1
                    or sum(map(len, saved["map_point_history"])) != event["floor"]
                    or type(saved["num_reloads"]) is not int or saved["num_reloads"] < 0):
                return False
        except (OSError, ValueError, TypeError, LookupError, RecursionError):
            return False
        try:
            actual = reload_hash(ENGINE, source)
        except (OSError, RuntimeError, ValueError) as exc:
            reason = str(exc).strip() or type(exc).__name__
            raise JournalError(f"读档自动保存校验失败，{reason}") from exc
        if not valid_hash(actual):
            raise JournalError("读档自动保存校验失败，重放程序返回的存档摘要无效。")
        return actual.upper() == target

    def _lineage(self, records):
        streams = {}
        saves = defaultdict(list)
        parents = {}
        head = None
        total = 0
        for event in records:
            stream, seq, kind = event.get("stream"), event.get("seq"), event.get("type")
            if (event.get("schema") != SCHEMA or not isinstance(stream, str) or not _KEY.fullmatch(stream)
                    or not positive(seq) or kind not in ("start", "load", "save", "frame", "action",
                                                         "combat_begin", "combat_end", "gap", "end")):
                raise JournalError("操作日志格式或分支标识无效。")
            if stream not in streams:
                if seq != 1 or kind not in ("start", "load"):
                    raise JournalError("缺少开局或读档记录，无法确定主线。")
                if kind == "load":
                    checkpoint = event.get("checkpoint")
                    if not valid_hash(checkpoint):
                        raise JournalError("未记录实际加载的存档，无法核实读档分支。")
                    cursors = {(s["stream"], s["through"]) for s in saves[checkpoint.upper()]}
                    parent, through = event.get("parentStream"), event.get("through")
                    if parent is not None or through is not None:
                        if not isinstance(parent, str) or not positive(through):
                            raise JournalError("读档缺少唯一、有效的父分支位置。")
                        cursors &= {(parent, through)}
                    elif not cursors and head and self._verified_rewrite(streams[head], event):
                        # Only the preceding load is retained. Never infer a
                        # cursor from a matching floor, timestamp or file name.
                        prior = streams[head][0]["checkpoint"].upper()
                        cursors = {(name, 1) for name, chain in streams.items()
                                   if chain[0]["type"] == "load" and chain[0]["checkpoint"].upper() == prior}
                    if len(cursors) != 1:
                        raise JournalError("读档找不到唯一的保存位置，已停止合并分支。")
                    parents[stream] = cursors.pop()
                    self.reloads.append(event.get("floor", 0))
                elif streams:
                    raise JournalError("同一局有多个独立起点，无法确认主线。")
                streams[stream] = []
                head = stream
            elif kind in ("start", "load"):
                raise JournalError("录制分支标识被重复使用。")
            chain = streams[stream]
            if chain and chain[-1]["type"] == "end":
                raise JournalError("结束标记之后出现额外操作。")
            if seq != len(chain) + 1:
                raise JournalError("操作日志序号重复或中断，无法可靠恢复主线。")
            if kind == "save":
                through = event.get("through")
                if not valid_hash(event.get("checkpoint")) or not positive(through) or through >= seq:
                    raise JournalError("保存时的操作位置无效。")
                saves[event["checkpoint"].upper()].append(event)
            if kind == "action":
                total += 1
            chain.append(event)
        if head is None:
            raise JournalError("缺少操作日志。")
        path, limit = [], len(streams[head])
        while True:
            path.append(streams[head][:limit])
            if head not in parents:
                break
            head, limit = parents[head]
        events = [event for part in reversed(path) for event in part]
        self.discarded = total - sum(e["type"] == "action" for e in events)
        return events

    def sessions(self, frames_root):
        return [Path(frames_root) / name for name in dict.fromkeys(k[0] for k in self.frames)]

    def filter_combat(self, log):
        result = {}
        for floor, attempts in self.attempts.items():
            found = {a["attempt"]: a for a in log.get(floor, [])}
            if attempts[-1] in found:
                result[floor] = [found[a] for a in attempts if a in found]
            else:
                self.warn(f"第 {floor} 层最终战斗缺少操作日志，不能核对逐手操作。")
        return result

    def _finished_boss(self, run, load, encounter, end):
        """A post-fight reload can cut off the journal's combat_end at the save cursor."""
        from room_replay import archive_for
        directory = archive_for(run, root=self.root)
        if not directory:
            return False
        for path in directory.glob("*-finished-room-*.save"):
            try:
                data = path.read_bytes()
                if hashlib.sha256(data).hexdigest().upper() != load["checkpoint"].upper():
                    continue
                saved = json.loads(data)
                room = saved["pre_finished_room"]
                players = saved["players"]
                return (saved["start_time"] == run["start_time"] and saved["rng"]["seed"] == run["seed"]
                        and saved["current_act_index"] == end["act"]
                        and sum(map(len, saved["map_point_history"])) == end["floor"]
                        and room["is_pre_finished"] is True and room["room_type"] == "boss"
                        and room["encounter_id"] == encounter and len(players) == 1
                        and positive(players[0]["current_hp"]) and players[0]["current_hp"] == end["hp"])
            except (OSError, ValueError, TypeError, LookupError):
                continue
        return False

    def confirm_victory(self, run, attempt, encounter, final_hp):
        """Keep the full lineage for audit, but stop analytical inputs at the last fight."""
        end = attempt["end"]
        start = self.order.get(("combat_begin", attempt["attempt"]))
        if (start is None or self.events[-1]["type"] != "end" or self.events[-1].get("won") is not True
                or self.attempts[end["floor"]][-1:] != [attempt["attempt"]]):
            return False
        boundary = None
        hp = end["hp"]
        for event in self.events[start:]:
            kind = event["type"]
            if (event.get("floor") != end["floor"] or event.get("act") != end["act"] or kind == "gap"
                    or kind == "combat_begin" and event["_order"] != start):
                return False
            if kind == "combat_end":
                state = event.get("state") or {}
                if (boundary is not None or event.get("attempt") != attempt["attempt"]
                        or event.get("won") is not True or not isinstance(state, dict)
                        or not positive(state.get("hp")) or state["hp"] != hp):
                    return False
                boundary = event["_order"]
            elif kind == "load" and boundary is None:
                if not self._finished_boss(run, event, encounter, end):
                    return False
                boundary = event["_order"]
            elif kind == "frame" and boundary is not None and event.get("kind") == "COMBAT":
                return False
            elif kind == "action":
                before, after = event.get("before"), event.get("after")
                if (boundary is None or event["_capture"] < boundary
                        or not isinstance(before, dict) or not isinstance(after, dict)
                        or not positive(before.get("hp")) or before["hp"] != hp or not positive(after.get("hp"))):
                    return False
                hp = after["hp"]
        if boundary is None or hp != final_hp:
            return False
        self.frames = {key: e for key, e in self.frames.items() if e["_order"] < boundary}
        self.after_victory = sum(e["_order"] > boundary for e in self.actions)
        self.actions = [e for e in self.actions if e["_order"] < boundary]
        return True

    def checkpoints(self, files, key=None, *, through=None):
        # Compare the full file digest. A filename or modification time alone
        # cannot distinguish an abandoned branch on the same floor.
        cutoff = self.order.get(key, len(self.events)) if through is None else through
        allowed = {}
        for event in self.saves:
            i = event["_order"]
            if event["type"] == "save":
                i -= event["seq"] - event["through"]
            if i <= cutoff:
                allowed[event["checkpoint"].upper()] = i
        verified = []
        for path in files:
            try:
                stat = path.stat()
                file_key = path, stat.st_size, stat.st_mtime_ns
                if file_key not in self._verified:
                    self._verified[file_key] = hashlib.sha256(path.read_bytes()).hexdigest().upper()
                digest = self._verified[file_key]
            except OSError:
                continue
            if digest in allowed:
                verified.append((allowed[digest], path))
        return [p for _, p in sorted(verified, reverse=True)]

    def active(self, event):
        return not any((event["stream"], n) in self.unsafe for n in (0, event["floor"]))

    def entries(self, folder, *, floor=None):
        return [entry for entry, _ in self.verified_entries(folder, floor=floor)]

    def verified_entries(self, folder, *, floor=None):
        """Stream the exact bytes that passed the journal check, in play order."""
        import review
        by_number = defaultdict(list)
        for item in review.frame_files(folder):
            by_number[item[1]].append(item)
        for (session, sn), event in self.frames.items():
            if session != folder.name or (floor is not None and event["floor"] != floor):
                continue
            candidates = by_number[sn]
            mirror = self.root / "observations" / event["stream"] / f"{event['seq']}.bin"
            options = [e[0] for e in candidates] + [mirror]
            for path in options:
                try:
                    data = path.read_bytes()
                except OSError:
                    continue
                if hashlib.sha256(data).hexdigest().upper() != event["sha"].upper():
                    continue
                source = next((e for e in candidates if e[0] == path), None)
                if source is None:
                    self.restored.add((session, sn))
                yield (path, sn, event.get("kind", ""), bool(event.get("peek"))), data
                break
            else:
                # A missing combat observation is recoverable from the committed inputs.
                # The battle pass records the gap and reports any actual failure.
                if (session, sn) not in self.combat_frames:
                    self.warn(f"第 {event.get('floor', 0)} 层存在未取得的决策画面。")
