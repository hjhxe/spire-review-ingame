"""Replay legal room actions in an isolated game host using a recorded checkpoint."""
from __future__ import annotations

import base64
from collections import Counter, defaultdict, deque
from contextlib import suppress
import hashlib
import json
import os
from math import log2, sqrt
from pathlib import Path
from queue import Empty, Queue
from statistics import fmean, stdev
import struct
import subprocess
from threading import Thread

import review

REVISION = 22
SAMPLE_BATCHES = (4, 8, 16, 32)
ENGINE = review.HERE.parent / "replay-engine"


def supported_gain(scores, option, baseline):
    """Discount a paired advantage for noise. Both halves must agree."""
    gaps = [a - b for a, b in zip(scores[option], scores[baseline])]
    n = len(gaps)
    if min(fmean(gaps[:n//2]), fmean(gaps[n//2:])) <= 0:
        return 0.0
    multiplier = 3 + 0.25 * log2(len(scores) - 1)
    noise = multiplier * stdev(gaps) / sqrt(n)
    mean = fmean(gaps)
    return max(0.0, mean - max(0.001, noise))


def conservative_loss(scores, picked):
    """Only after the full budget, when no unique leader could be established."""
    if (picked not in scores or len(scores) < 3 or
            any(len(values) != SAMPLE_BATCHES[-1] for values in scores.values())):
        return None
    gain = max(supported_gain(scores, i, picked) for i in scores if i != picked)
    return gain or None


def comparison_status(scores, unchanged):
    """A conservative stopping heuristic, not a calibrated confidence interval."""
    n = len(next(iter(scores.values())))
    if unchanged:
        # All branches reproduced their complete visible trajectories under fresh seeds.
        return "stable"
    if n < 8:
        return "uncertain"
    leader = max(scores, key=lambda i: fmean(scores[i]))
    # Check the leader against every rival on the SAME draws. Require both
    # halves to agree and a wider margin when there are many competitors.
    return ("stable" if all(supported_gain(scores, leader, other) > 0
                            for other in scores if other != leader) else "uncertain")


def paired_estimates(source, legal, simulate):
    """Advance one branch per yield, so priority changes and cancellation still work."""
    scores = {i: [] for i in legal}
    initial = {}
    unchanged = True
    for sample in range(SAMPLE_BATCHES[-1]):
        seed = int.from_bytes(hashlib.sha256(f"{source}:{sample}".encode()).digest()[:8], "little")
        for index in legal:
            result = simulate(index, seed)
            if result is None:
                # Dropping a failed draw would bias a branch against rare outcomes.
                return "failed", {}
            score, trajectory = result
            scores[index].append(score)
            if sample == 0:
                initial[index] = (score, trajectory)
            elif (score, trajectory) != initial[index]:
                unchanged = False
            yield
        n = sample + 1
        if n in SAMPLE_BATCHES:
            status = comparison_status(scores, unchanged)
            if status == "stable" or n == SAMPLE_BATCHES[-1]:
                return status, scores


def consistent_gold_gain(deltas, samples):
    """Annotate a gain only if every completed draw shows the same positive net change."""
    if not samples or len(deltas) != samples or len(set(deltas)) != 1:
        return None
    gain = deltas[0]
    return gain if gain is not None and gain > 0 else None


def archive_for(run):
    seed, started = run.get("seed"), run.get("start_time")
    if not isinstance(seed, str) or not isinstance(started, int):
        return None
    key = hashlib.sha256(seed.encode("utf-8")).hexdigest()[:16].upper()
    directory = review.OUTPUT / "checkpoints" / f"{started}-{key}"
    return directory if directory.is_dir() else None


def available(run, engine=None):
    engine = engine or ENGINE
    return (engine / "dotnet/dotnet.exe").is_file() and (engine / "host/SpireHost.dll").is_file() and archive_for(run) is not None


class ReplayProcess:
    def __init__(self, directory):
        self.directory = directory
        self.process = None
        self.failed = False
        self.error = ""

    def _start(self):
        self.messages = Queue()
        self.diagnostics = deque(maxlen=8)
        environment = {key: value for key, value in os.environ.items()
                       if not key.upper().startswith(("STEAM", "DOTNET_", "CORECLR_", "COMPLUS_"))}
        environment["SPIREHOST_GAME_DIR"] = str(self.directory / "game")
        self.process = subprocess.Popen(
            [str(self.directory / "dotnet/dotnet.exe"), str(self.directory / "host/SpireHost.dll"), "--room-replay-serve"],
            cwd=self.directory, env=environment,
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, encoding="utf-8", errors="replace",
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        Thread(target=self._read, args=(self.process.stdout, self.messages), daemon=True).start()
        Thread(target=self._read_diagnostics, args=(self.process.stderr, self.diagnostics), daemon=True).start()

    @staticmethod
    def _read(stream, messages):
        try:
            for line in stream:
                if line.startswith("@room-replay "):
                    messages.put(line[len("@room-replay "):])
        finally:
            messages.put(None)

    @staticmethod
    def _read_diagnostics(stream, buffer):
        for line in stream:
            buffer.append(line.strip()[:300])

    def request(self, file, actions, flags, fork=-1, seed=0):
        if self.failed:
            raise RuntimeError("房间重放进程已停止")
        command = dict(save=str(file), actions=actions, flags=flags & 0xFFFFFFFF, fork=fork, seed=seed)
        try:
            if self.process is None:
                self._start()
            self.process.stdin.write(json.dumps(command) + "\n")
            self.process.stdin.flush()
            response = self.messages.get(timeout=45)
            if response is None:
                raise EOFError
            response = json.loads(response)
            self.evidence = response.get("evidence")
            return base64.b64decode(response["frame"], validate=True) if response.get("frame") else None
        except (OSError, Empty, EOFError, ValueError) as exc:
            self.failed = True
            status = self.process.poll() if self.process is not None else None
            if status is None and isinstance(exc, EOFError) and self.process is not None:
                with suppress(subprocess.TimeoutExpired):
                    status = self.process.wait(timeout=0.3)
            detail = f"退出代码 0x{status & 0xffffffff:08X}" if status else "等待重放响应超时" if isinstance(exc, Empty) else str(exc)
            if fatal := next((line for line in reversed(getattr(self, "diagnostics", ()))
                              if line.startswith("SPIREHOST_FATAL ")), ""):
                detail = fatal.removeprefix("SPIREHOST_FATAL ")
            self.error = f"房间重放进程失去连接（{detail or '未返回结果'}）"
            self.close()
            raise RuntimeError(self.error) from None

    def close(self):
        process, self.process = self.process, None
        if process is None:
            return
        with suppress(OSError):
            process.stdin.close()
        try:
            process.wait(timeout=1)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait()
        with suppress(OSError):
            process.stdout.close()
            process.stderr.close()


def trailer_entries(frame, schema):
    """Directory entries of the trailer tables that follow the 16 base tables."""
    tail = max((int(row[3]) + int(row[1]) * int(row[2]) * 4 for row in frame.directory), default=schema.DATA_OFFSET)
    entries = []
    for _ in range(int(frame.header[schema.H.N_TABLES]) - schema.N_TABLES):
        kind, rows, columns, offset, checksum = struct.unpack_from("<iiiiI", frame.payload, tail)
        entries.append((int(kind), int(rows), int(columns), int(offset), int(checksum)))
        tail = offset + rows * columns * 4
    return entries


def complete_layout(frame, reference, schema):
    return [(k, c) for k, _, c, _, _ in trailer_entries(frame, schema)] == [
        (k, c) for k, _, c, _, _ in trailer_entries(reference, schema)]


def public_key(frame, schema, *, omit_prompt_source=False):
    """Index candidates by their public state. Final matches verify the entire frame."""
    start = schema.GLOBAL_OFFSET
    fields = frame.payload[start:start + 4 * len(frame.gvals)]
    if omit_prompt_source:
        fields = bytearray(fields)
        for field in (schema.G.PROMPT_SOURCE_CAT, schema.G.PROMPT_SOURCE_ID):
            struct.pack_into("<i", fields, int(field) * 4, 0)
    digest = hashlib.sha256(fields)
    for table, rows, columns, _, _ in frame.directory:
        if rows:
            digest.update(struct.pack("<iii", int(table), int(rows), int(columns)))
            values = frame.table(int(table))
            digest.update(values.tobytes())
    return digest.digest()


def trace_keys(trace, schema):
    """An older recorder may omit the source of a card-selection prompt."""
    return [(public_key(frame, schema),
             frame.kind == schema.Kind.CARD_SELECT
             and frame.gvals[schema.G.PROMPT_SOURCE_CAT] == 0
             and frame.gvals[schema.G.PROMPT_SOURCE_ID] == 0)
            for _, frame, _ in trace]


def trace_positions(frame, keys, schema, start=0):
    exact = public_key(frame, schema)
    prompt = public_key(frame, schema, omit_prompt_source=True) if frame.kind == schema.Kind.CARD_SELECT else None
    return (i for i in range(start, len(keys))
            if keys[i][0] == exact or (keys[i][1] and keys[i][0] == prompt))


def next_trace_position(frame, trace, keys, schema, start, returns=()):
    matches = trace_positions(frame, keys, schema, start)
    position = next(matches, None)
    if position is None or frame.kind != schema.Kind.REWARD:
        return position
    # The UI can close and reopen the same reward screen without taking a reward.
    # Follow its recorded action after any unlogged view changes on the same floor.
    floor = frame.gvals[schema.G.TOTAL_FLOOR]
    seats = frame.table(schema.Table.SEATS)
    for later in matches:
        cursor = position
        while cursor < later:
            if cursor + 2 <= later and trace[cursor + 1][0] in returns:
                cursor += 2
                continue
            _, recorded, action = trace[cursor]
            other_seats = recorded.table(schema.Table.SEATS)
            if (action >= 0 or recorded.gvals[schema.G.TOTAL_FLOOR] != floor or
                    recorded.kind not in (schema.Kind.REWARD, schema.Kind.MAP) or
                    other_seats.shape != seats.shape or not (other_seats == seats).all()):
                break
            cursor += 1
        if cursor < later:
            break
        position = later
    return position


def exact_public_match(frame, recorded, schema):
    if frame.vocab_hash != recorded.vocab_hash or frame.kind != recorded.kind:
        return False
    if not frame.gvals[schema.G.IN_COMBAT]:
        evidence = getattr(frame, "relic_digest", None)
        if not evidence or evidence != getattr(recorded, "relic_digest", None):
            return False
    # Directory, hashes, all rows and every auxiliary table are inside this range.
    return frame.payload[schema.GLOBAL_OFFSET:] == recorded.payload[schema.GLOBAL_OFFSET:]


class RoomReplay:
    def __init__(self, run, engine=None, desktop=False):
        self.directory = archive_for(run)
        if desktop:
            from replay_desktop import DesktopReplay

            self.client = DesktopReplay(engine or ENGINE)
        else:
            self.client = ReplayProcess(engine or ENGINE)
        self.ledger = None
        self.check_cancelled = lambda: None
        self.floors = {}
        self.checkpoints = defaultdict(list)
        if self.directory is not None:
            for file in sorted(self.directory.glob("act-*-room-*-*.save")):
                _, act, _, room, *_ = file.name.split("-")
                if act.isdecimal() and room.isdecimal():
                    self.checkpoints[int(act), int(room)].append(file)

    def close(self):
        self.client.close()

    def _native(self, backend, file, actions, fork=-1, seed=0):
        self.check_cancelled()
        payload = self.client.request(file, actions, int(backend.engine.model.reset_flags), fork, seed)
        self.check_cancelled()
        if payload is None:
            return None
        from reward_actions import certified_frame
        return certified_frame(backend.decode(payload), getattr(self.client, "evidence", None), backend)

    def _trace(self, backend, folder, entries, logs, floor):
        key = folder.name, floor
        if key not in self.floors:
            self.floors[key] = [(serial, frame, action) for serial, _, _, frame, _, action
                               in review.recorded_decisions(folder, entries, backend, logs,
                                                               ledger=self.ledger, vocab=backend.vocab())]
        return self.floors[key]

    def _locate(self, backend, target, observed, folder, entries, logs):
        s = backend.schema
        floor = int(target.gvals[s.G.TOTAL_FLOOR])
        act, room = int(target.gvals[s.G.ACT_INDEX]) + 1, int(target.gvals[s.G.ACT_FLOOR])
        trace = [entry for entry in self._trace(backend, folder, entries, logs, floor) if entry[0] <= observed["serial"]]
        if not trace or trace[-1][0] != observed["serial"]:
            return None
        keys = trace_keys(trace, s)
        reward = observed["kind"] == "CARDREWARD"
        # The game exposes both zero- and one-based room counters at different boundaries.
        files = [file for index in (room, room + 1, room - 1) for file in self.checkpoints[act, index]]
        files.sort(key=lambda file: (reward != ("-finished-room-" in file.name), file.name))
        for file in files:
            initial = self._native(backend, file, [])
            if initial is None:
                continue
            reached = self._follow_trace(backend, file, [], initial, trace, keys, target=target)
            if reached is not None and exact_public_match(reached[0], target, s):
                return file, reached[1]
        return None

    def _follow_trace(self, backend, file, prefix, current, trace, keys, target=None):
        s = backend.schema
        returns = review.reward_return_visits(trace, s)
        if target is not None and exact_public_match(current, target, s):
            return current, prefix
        position = (next_trace_position(current, trace, keys, s, 0, returns) if current.kind == s.Kind.REWARD
                    else max(trace_positions(current, keys, s), default=None))
        if position is None:
            return None
        while position < len(keys) - 1:
            action = trace[position][2]
            options = [action] if 0 <= action < current.n_actions else range(current.n_actions)
            matches = []
            for index in options:
                frame = self._native(backend, file, [*prefix, index])
                if frame is None:
                    continue
                next_position = next_trace_position(frame, trace, keys, s, position + 1, returns)
                if next_position is not None:
                    matches.append((next_position, index, frame))
            if len(matches) != 1:
                return None
            position, index, frame = matches[0]
            prefix.append(index)
            current = frame
            if target is not None and exact_public_match(current, target, s):
                return current, prefix
        return current, prefix

    def choices(self, backend, pending, following, session, serial, expected, folder, entries, logs):
        from review_nodes import clean_choice, deck_changes

        before, picked, labels, observed, context = pending
        s = backend.schema
        if before.kind in (s.Kind.CARD_REWARD, s.Kind.BUNDLE):
            legal = review.card_reward_options(before, s)
        else:
            verbs = {s.Verb.CHOOSE_OPTION, s.Verb.PICK_OFFER_CARD}
            if before.kind == s.Kind.SHOP:
                verbs.add(s.Verb.PROCEED)
            legal = [i for i, row in enumerate(before.table(s.Table.ACTIONS)) if row[s.ActionCol.VERB] in verbs]
        if len(legal) < 2 or picked not in legal:
            return []
        observed["alternatives_blocked"] = True
        if not getattr(before, "relic_digest", None):
            observed["replay_status"] = "缺少本次选择的遗物状态记录，备选未估值"
            return []
        observed["replay_status"] = "正在核对选择前的局面"
        location = self._locate(backend, before, observed, folder, entries, logs)
        yield
        if location is None:
            observed["replay_status"] = "选择前的遗物状态或局面未与录像对齐，备选未估值"
            return []
        file, prefix = location
        actual = self._reach_recorded_result(backend, file, [*prefix, picked], following,
                                             folder, entries, logs, observed, serial)
        if actual is None:
            observed["replay_status"] = "实选结果与录像不一致"
            return []
        names = review.game_choice_titles(backend.mod.parent.parent)
        vocab = backend.vocab()

        titles = {}
        for index in legal:
            recorded_label = labels.get(index, "")
            if not recorded_label or recorded_label.startswith("选择选项 #"):
                recorded_label = self._label(backend, before, index, names, vocab)
            titles[index] = clean_choice(recorded_label)
        repeats = Counter(titles.values())
        key = f"{session}:native:{observed['serial']}"
        backend.engine.games[key] = context
        try:
            real_payload = bytes(actual.payload)
            real_eval = backend.evaluate(backend.decode(real_payload), real_payload, key, serial, picked, True, expected)
            played_win = review.probability(real_eval.get("pwin"))
            if played_win is None or real_eval.get("model") != observed["model"]:
                observed["replay_status"] = "当前模型无法读取重放结果"
                return []
            observed["actual_win"] = played_win
            observed["replay_status"] = "正在比较各项预计胜率"
            # Only identical peek calls within this frozen decision context can be reused.
            cache = {}
            continuations = defaultdict(set)

            gold_deltas = defaultdict(list)

            def record_result(index, frame, nested):
                seats = frame.table(s.Table.SEATS)
                if len(seats) == 1 and observed.get("gold") is not None:
                    gold_deltas[index].append(int(seats[0, s.SeatCol.GOLD]) - observed["gold"])
                if nested:
                    changes = deck_changes(observed, review.room_inventory(frame, s, vocab, names))
                    continuations[index].add("、".join(changes))

            rounds = 0

            def simulate(index, seed):
                nonlocal rounds
                if index == legal[0]:
                    rounds += 1
                    observed["replay_status"] = f"正在比较预计胜率 · 第 {rounds} 组"
                return self._score_branch(backend, file, prefix, index, seed, following, key, serial,
                                          expected, observed["model"], cache, record_result)

            status, scores = yield from paired_estimates(observed["id"], legal, simulate)
            if status == "uncertain":
                loss = conservative_loss(scores, picked)
                if loss is not None:
                    status = "conservative"
                    observed["conservative_loss"] = loss
            observed["comparison"] = status
            observed["alternatives_blocked"] = not scores
            observed["replay_status"] = "" if scores else "部分模拟未完成，无法比较预计胜率"
            choices = []
            for index in legal:
                label = titles[index]
                if repeats[label] > 1:
                    label = f"{label}（选项 {index + 1}）"
                values = scores.get(index, [])
                # Only identical complete trajectories may supply a single concrete follow-up.
                if len(values) == SAMPLE_BATCHES[0] and len(continuations[index]) == 1:
                    change = next(iter(continuations[index]))
                    if change:
                        label += " · 模拟" + change
                choices.append(dict(label=label, win=fmean(values) if values else None,
                                    played=index == picked, replay_samples=len(values),
                                    gold_gain=consistent_gold_gain(gold_deltas[index], len(values))))
            return sorted(choices, key=lambda item: item["win"] or 0, reverse=True)
        finally:
            backend.engine.games.pop(key, None)

    def _reach_recorded_result(self, backend, file, prefix, following, folder, entries, logs, observed, serial):
        schema = backend.schema
        trace = [entry for entry in self._trace(backend, folder, entries, logs, observed["floor"])
                 if observed["serial"] < entry[0] <= serial]
        keys = trace_keys(trace, schema)
        for _ in range(8):
            frame = self._native(backend, file, prefix)
            if frame is None:
                return None
            if exact_public_match(frame, following, schema):
                return frame
            if keys and keys[-1][0] == public_key(following, schema) and next(trace_positions(frame, keys, schema), None) is not None:
                reached = self._follow_trace(backend, file, prefix, frame, trace, keys)
                if reached is not None and exact_public_match(reached[0], following, schema):
                    return reached[0]
                return None
            if frame.n_actions != 1 or int(frame.gvals[schema.G.TOTAL_FLOOR]) != int(following.gvals[schema.G.TOTAL_FLOOR]):
                return None
            prefix.append(0)
        return None

    @staticmethod
    def _label(backend, frame, index, names, vocab):
        s = backend.schema
        action = frame.table(s.Table.ACTIONS)[index]
        if action[s.ActionCol.VERB] == s.Verb.PROCEED:
            return "离开商店"
        if frame.kind == s.Kind.REST:
            option = frame.table(s.Table.OPTIONS)[action[s.ActionCol.SRC_ROW]]
            name = vocab.name("rest_option", int(option[s.OptionCol.KEY_ID]))
            return {"HEAL": "睡觉", "SMITH": "升级卡牌"}.get(name, review.asset_name(name))
        return review.branch_label(frame, index, s, vocab, names)

    def _score_branch(self, backend, file, prefix, index, seed, reference, key, serial, expected, model, cache, record_result=None):
        s = backend.schema
        nested = {s.Kind.CARD_SELECT, s.Kind.CONFIRM, s.Kind.CARD_REWARD, s.Kind.BUNDLE}
        actions = [*prefix, index]
        trajectory = []
        for _ in range(12):
            frame = self._native(backend, file, actions, fork=len(prefix), seed=seed)
            if frame is None:
                return None
            if (not complete_layout(frame, reference, s) or
                    (not frame.gvals[s.G.IN_COMBAT] and not getattr(frame, "relic_digest", None))):
                return None
            payload = bytes(frame.payload)
            # HOST_US is the duration of encoding the observation. Ignore ONLY
            # this transport field for reuse, never edit the payload sent to Advisor.
            timing = int(s.H.HOST_US) * 4
            digest = hashlib.sha256(payload[:timing] + payload[timing + 4:]).digest()
            identity = (actions[-1], digest, getattr(frame, "relic_digest", None))
            trajectory.append(identity)
            result = cache.get(identity)
            if result is None:
                result = backend.evaluate(backend.decode(payload), payload, key, serial, actions[-1], True, expected)
                if len(cache) < 128:
                    cache[identity] = result
            if result.get("model") != model:
                return None
            if frame.kind not in nested:
                if record_result is not None:
                    record_result(index, frame, len(trajectory) > 1)
                score = review.probability(result.get("pwin"))
                return (score, trajectory) if score is not None else None
            decision = next((option["row"] for option in result.get("actions", ()) if not option.get("banned")), None)
            if not isinstance(decision, int) or not 0 <= decision < frame.n_actions:
                return None
            actions.append(decision)
        return None
