"""Replay legal room actions in an isolated game host using a recorded checkpoint."""
from __future__ import annotations

import base64
from collections import Counter, defaultdict, deque
from contextlib import suppress
import hashlib
import json
import os
from pathlib import Path
from queue import Empty, Queue
from statistics import fmean
import struct
import subprocess
from threading import Thread

import review

REVISION = 11
SAMPLES = 3
ENGINE = review.HERE.parent / "replay-engine"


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


def model_payload(frame, reference, schema):
    """Pad a replay frame with the reference's extra tables when they are empty.

    The recorder writes a fixed superset of trailer tables, so a replay frame can
    carry fewer tables even though the state is identical.  Adding the missing
    tables is only safe while they are empty; a missing table with rows carries
    data the replay did not produce, so the frames cannot be compared.
    """
    count = int(frame.header[schema.H.N_TABLES])
    wanted = int(reference.header[schema.H.N_TABLES])
    if count == wanted:
        return bytes(frame.payload)
    if count > wanted:
        return None
    present = {kind for kind, _, _, _, _ in trailer_entries(frame, schema)}
    missing = [entry for entry in trailer_entries(reference, schema) if entry[0] not in present]
    if count + len(missing) != wanted or any(rows for _, rows, _, _, _ in missing):
        return None
    from spire.proto import fnv1a32

    payload = bytearray(frame.payload)
    for kind, rows, columns, _, _ in missing:
        payload.extend(struct.pack("<iiiiI", kind, 0, columns, len(payload) + schema.DIR_STRIDE * 4, fnv1a32(b"")))
    struct.pack_into("<i", payload, schema.H.N_TABLES * 4, wanted)
    struct.pack_into("<i", payload, schema.H.FRAME_BYTES * 4, len(payload))
    return bytes(payload)


def public_key(frame, schema, *, omit_prompt_source=False, ignore_display=True):
    """Digest of the public state used to find a recorded frame in the walk.

    The headless host keeps the relic's own counter, but the game only refreshes the
    *display* value it encodes when the UI does, so a display-only counter can differ
    while the state is identical.  Leaving it out here lets the walk continue; the
    decision itself is still verified byte-for-byte by :func:`exact_public_match`.
    """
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
            if ignore_display and int(table) == int(schema.Table.RELICS):
                values = values.copy()
                values[:, int(schema.RelicCol.COUNTER)] = -1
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


def same_public_state(left, right, schema):
    """Compare the base tables and the trailers the replay actually produces.

    The recorder may write trailer tables the installed encoder cannot reproduce.
    Those are left out of the comparison; the model call afterwards decides whether
    the frame is usable at all (it rejects frames whose table set is too small).
    The display-only relic counter is ignored because the headless host never
    refreshes it.
    """
    if list(left.gvals) != list(right.gvals):
        return False
    right_tables = {int(table): (rows, columns) for table, rows, columns, _, _ in right.directory}
    for table, rows, columns, _, _ in left.directory:
        if not rows:
            continue
        expected = right_tables.get(int(table))
        if expected != (rows, columns):
            return False
        left_rows, right_rows = left.table(int(table)), right.table(int(table))
        if int(table) == int(schema.Table.RELICS):
            left_rows = left_rows.copy()
            right_rows = right_rows.copy()
            left_rows[:, int(schema.RelicCol.COUNTER)] = -1
            right_rows[:, int(schema.RelicCol.COUNTER)] = -1
        if left_rows.tobytes() != right_rows.tobytes():
            return False
    right_trailers = {kind: (rows, columns, offset)
                      for kind, rows, columns, offset, _ in trailer_entries(right, schema)}
    for kind, rows, columns, offset, _ in trailer_entries(left, schema):
        expected = right_trailers.get(kind)
        if expected is None or expected[0] != rows or expected[1] != columns:
            return False
        if left.payload[offset:offset + rows * columns * 4] != \
                right.payload[expected[2]:expected[2] + rows * columns * 4]:
            return False
    return True


def exact_public_match(frame, recorded, schema):
    if frame.vocab_hash != recorded.vocab_hash:
        return False
    if frame.payload[schema.GLOBAL_OFFSET:] == recorded.payload[schema.GLOBAL_OFFSET:]:
        return True
    return same_public_state(frame, recorded, schema)


def selected_cards(steps, schema, vocab, names):
    cards, pending = [], []
    for frame, index in steps:
        action = frame.table(schema.Table.ACTIONS)[index]
        verb = action[schema.ActionCol.VERB]
        if verb == schema.Verb.SELECT_CARD:
            if pending and frame.gvals[schema.G.SEL_COUNT] == 0:
                cards.extend(pending)
                pending.clear()
            if name := review.card_action_name(frame, action, schema, vocab, names):
                pending.append(name)
            continue
        if verb != schema.Verb.CANCEL:
            cards.extend(pending)
        pending.clear()
        if verb == schema.Verb.PICK_OFFER_CARD and (name := review.card_action_name(frame, action, schema, vocab, names)):
            cards.append(name)
    return cards + pending


class RoomReplay:
    def __init__(self, run, engine=None, desktop=False):
        self.directory = archive_for(run)
        if desktop:
            from replay_desktop import DesktopReplay

            self.client = DesktopReplay(engine or ENGINE)
        else:
            self.client = ReplayProcess(engine or ENGINE)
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
        payload = self.client.request(file, actions, int(backend.engine.model.reset_flags), fork, seed)
        return backend.decode(payload) if payload is not None else None

    def _trace(self, backend, folder, entries, logs, floor):
        key = folder.name, floor
        if key not in self.floors:
            self.floors[key] = [(serial, frame, action) for serial, _, _, frame, _, action
                               in review.recorded_decisions(folder, entries, backend, logs)]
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

    def _follow_trace(self, backend, file, prefix, current, trace, keys, steps=None, target=None):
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
            if steps is not None:
                steps.append((current, index))
            prefix.append(index)
            current = frame
            if target is not None and exact_public_match(current, target, s):
                return current, prefix
        return current, prefix

    def choices(self, backend, pending, following, session, serial, expected, folder, entries, logs):
        from review_nodes import clean_choice

        before, picked, labels, observed, context, _menus, _opener = pending
        s = backend.schema
        if before.kind == s.Kind.CARD_REWARD:
            legal = review.card_reward_options(before, s)
        else:
            verbs = {s.Verb.CHOOSE_OPTION, s.Verb.PICK_OFFER_CARD}
            if before.kind == s.Kind.SHOP:
                verbs.add(s.Verb.PROCEED)
            legal = [i for i, row in enumerate(before.table(s.Table.ACTIONS)) if row[s.ActionCol.VERB] in verbs]
        if len(legal) < 2 or picked not in legal:
            return []
        observed["replay_status"] = "录制画面未能与房间存档对齐"
        location = self._locate(backend, before, observed, folder, entries, logs)
        yield
        if location is None:
            return []
        file, prefix = location
        actual_steps = []
        actual = self._reach_recorded_result(backend, file, [*prefix, picked], following,
                                             folder, entries, logs, observed, serial, actual_steps)
        if actual is None:
            observed["replay_status"] = "实选结果与录像不一致"
            return []
        names = review.game_choice_titles(backend.mod.parent.parent)
        vocab = backend.vocab()

        def describe(frame, steps):
            return review.choice_outcome(observed, frame, s, vocab, names, selected_cards(steps, s, vocab, names))

        titles = {}
        for index in legal:
            recorded_label = labels.get(index, "")
            if not recorded_label or recorded_label.startswith("选择选项 #"):
                recorded_label = self._label(backend, before, index, names, vocab)
            titles[index] = clean_choice(recorded_label)
        repeats = Counter(titles.values())
        key = f"{session}:native:{serial}"
        backend.engine.games[key] = context
        try:
            real_payload = model_payload(actual, following, s) or bytes(actual.payload)
            real_eval = backend.evaluate(backend.decode(real_payload), real_payload, key, serial, picked, True, expected)
            played_win = review.probability(real_eval.get("pwin"))
            if played_win is None or real_eval.get("model") != observed["model"]:
                observed["replay_status"] = "当前模型无法读取重放结果"
                return []
            choices = []
            for index in legal:
                label = titles[index]
                if repeats[label] > 1:
                    label = f"{label}（选项 {index + 1}）"
                if index == picked:
                    item = dict(label=label, win=played_win, played=True, replay_samples=1)
                    if outcome := describe(actual, actual_steps):
                        item["outcomes"] = [outcome]
                    choices.append(item)
                    continue
                scores = []
                outcomes = []
                for sample in range(SAMPLES):
                    seed = int.from_bytes(hashlib.sha256(f"{observed['id']}:{sample}".encode()).digest()[:8], "little")
                    scored = self._score_branch(backend, file, prefix, index, seed, following, key, serial,
                                                expected, observed["model"], describe)
                    if scored is not None:
                        score, outcome = scored
                        scores.append(score)
                        if outcome is not None and outcome not in outcomes:
                            outcomes.append(outcome)
                    yield
                item = dict(label=label, win=fmean(scores) if len(scores) == SAMPLES else None, played=False,
                            replay_samples=len(scores))
                if outcomes and len(scores) == SAMPLES:
                    item["outcomes"] = outcomes
                choices.append(item)
            observed["replay_status"] = "房间重放已核对实选" if all(item["win"] is not None for item in choices) else "部分备选未完成房间重放"
            return sorted(choices, key=lambda item: (item["win"] is not None, item["win"] or 0), reverse=True)
        finally:
            backend.engine.games.pop(key, None)

    def _reach_recorded_result(self, backend, file, prefix, following, folder, entries, logs, observed, serial, steps=None):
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
                reached = self._follow_trace(backend, file, prefix, frame, trace, keys, steps)
                if reached is not None and exact_public_match(reached[0], following, schema):
                    return reached[0]
                return None
            if frame.n_actions != 1 or int(frame.gvals[schema.G.TOTAL_FLOOR]) != int(following.gvals[schema.G.TOTAL_FLOOR]):
                return None
            if steps is not None:
                steps.append((frame, 0))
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

    def _score_branch(self, backend, file, prefix, index, seed, reference, key, serial, expected, model, describe):
        s = backend.schema
        nested = {s.Kind.CARD_SELECT, s.Kind.CONFIRM, s.Kind.CARD_REWARD, s.Kind.BUNDLE}
        actions = [*prefix, index]
        steps = []
        for _ in range(12):
            frame = self._native(backend, file, actions, fork=len(prefix), seed=seed)
            if frame is None:
                return None
            payload = model_payload(frame, reference, s) or bytes(frame.payload)
            result = backend.evaluate(backend.decode(payload), payload, key, serial, actions[-1], True, expected)
            if result.get("model") != model:
                return None
            if frame.kind not in nested:
                score = review.probability(result.get("pwin"))
                return (score, describe(frame, steps)) if score is not None else None
            decision = next((option["row"] for option in result.get("actions", ()) if not option.get("banned")), None)
            if not isinstance(decision, int) or not 0 <= decision < frame.n_actions:
                return None
            steps.append((frame, decision))
            actions.append(decision)
        return None
