"""Publish recorded estimates first, then refine each floor and its alternatives."""
from collections import defaultdict, deque
from time import monotonic

import review
import room_replay


class AnalysisCancelled(BaseException):
    """An explicit user request; never save an unfinished report as complete."""
    # Like asyncio.CancelledError: broad per-frame error handlers must not swallow it.


def analyze(run_path, mod, emit, priority, progress, advisor=review.ADVISOR, sessions_override=None, replay_dir=None,
            desktop=False, check_cancelled=lambda: None):
    check_cancelled()
    run = review.read_json(run_path)
    replay = room_replay.RoomReplay(run, replay_dir, desktop) if room_replay.available(run, replay_dir) else None
    if replay is not None:
        replay.check_cancelled = check_cancelled
    try:
        return _analyze(run, run_path, mod, emit, priority, progress, advisor, sessions_override, replay, check_cancelled)
    finally:
        if replay is not None:
            replay.close()


def _analyze(run, run_path, mod, emit, priority, progress, advisor, sessions_override, replay, check_cancelled=lambda: None):
    check_cancelled()
    history = review.historic_floors(run, review.game_choice_titles(mod.parent.parent) if mod else None)
    sessions = (review.find_sessions(run, run_path, advisor / "frames")
                if sessions_override is None else sessions_override)
    if not sessions or mod is None:
        report = review.build_report(run_path, advisor=advisor, mod=mod, progress=progress)
        check_cancelled()
        emit(report)
        return report

    character = review.char_key((run.get("players") or [{}])[0].get("character"))
    recording = review.RecordingBackend(mod)
    ledger = review.reward_actions.load(review.OUTPUT / "reward-actions.jsonl", run)
    reward_log = ledger.labels(review.game_choice_titles(mod.parent.parent))
    vocab = recording.vocab()
    if replay is not None:
        replay.ledger = ledger
    logs = review.picked_actions(advisor, sessions)
    errors = []
    rows = {}
    groups = {}
    route_picks = {}
    progress("正在读取录制画面和决策日志…")
    for folder in sessions:
        entries = review.frame_files(folder)
        files = {entry[1]: entry for entry in entries}
        floors = defaultdict(list)
        for row, _ in review.scan_frames(folder, entries, recording, logs, character, errors, ledger=ledger,
                                         ledger_vocab=vocab, route_picks=route_picks):
            check_cancelled()
            rows[row["id"]] = row
            floors[row["floor"]].append(files[row["serial"]])
            if len(rows) % 250 == 0:
                progress(f"已读取 {len(rows)} 个录制画面…")
        for floor, floor_entries in floors.items():
            groups[(floor, folder)] = floor_entries

    def report(complete=False):
        result = review.assemble_report(run, run_path, history, sessions, list(rows.values()), errors, reward_log)
        if complete and replay is not None:
            if not replay.client.failed:
                result["room_replay_revision"] = room_replay.REVISION
            else:
                result["replay_failure"] = replay.client.error
                result["warnings"].insert(0, "部分备选的胜率暂未生成。")
        return result

    emit(report())
    check_cancelled()
    progress("已显示录制中的估值，正在启动模型…")
    backend = review.SpireNetBackend(mod, advisor / "models")
    scans = {key: review.scan_frames(key[1], entries, backend, logs, character, errors,
                                     tracker=f"{key[1].name}:floor:{key[0]}", defer=True, replay=replay,
                                     ledger=ledger, ledger_vocab=vocab, route_picks=route_picks)
             for key, entries in groups.items()}
    alternatives = {}
    by_floor = defaultdict(deque)
    total = len(rows)
    count = 0
    background_branch = False
    last_update = monotonic()
    focus_completed = set()

    while scans or alternatives:
        check_cancelled()
        floor, source = priority()
        key = by_floor[floor][0] if by_floor.get(floor) else None
        scan = next((item for item in scans if item[0] == floor), None)
        picked = source if source in alternatives else None
        if picked is None and scan is None:
            picked = key
        if picked is None and scan is None:
            scan = next(iter(scans), None)
            if background_branch or scan is None:
                picked = next(iter(alternatives), None)
            background_branch = not background_branch

        if picked is not None:
            row, field, work = alternatives[picked]
            try:
                next(work)
            except (StopIteration, ValueError, KeyError, IndexError, RuntimeError) as exc:
                if isinstance(exc, StopIteration):
                    if exc.value:
                        row[field] = exc.value
                else:
                    row["replay_status"] = f"备选未估值：{exc}"
                    row["alternatives_blocked"] = True
                    if len(errors) < 3:
                        errors.append(row["replay_status"])
                del alternatives[picked]
                by_floor[row["floor"]].remove(picked)
                if picked == source:
                    focus_completed.add(picked)
        else:
            try:
                row, jobs = next(scans[scan])
            except StopIteration:
                del scans[scan]
                if backend.engine is not None:
                    backend.engine.games.pop(f"{scan[1].name}:floor:{scan[0]}", None)
            else:
                count += 1
                rows[row["id"]] = row
                for origin, field, work in jobs:
                    alternatives[origin] = (rows[origin], field, work)
                    by_floor[row["floor"]].append(origin)
        now = monotonic()
        if now - last_update >= 1.0 or source in focus_completed:
            focus_completed.discard(source)
            selected = f" · 优先处理第 {floor} 层" if source and (source in alternatives or any(k[0] == floor for k in scans)) else ""
            progress(f"正在复算 {count}/{total} 个局面 · 待算备选 {len(alternatives)}{selected}")
            emit(report())
            last_update = now

    check_cancelled()
    return report(complete=True)
