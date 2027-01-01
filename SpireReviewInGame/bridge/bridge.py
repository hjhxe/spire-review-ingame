"""Small command-line bridge between the Godot mod and the local reviewer."""
from __future__ import annotations

import argparse
from collections import OrderedDict
from contextlib import closing
from datetime import datetime
import json
import os
from pathlib import Path
import re
import shutil
import sys
from time import monotonic, sleep

import advisor_models
import recording_source as recordings


def parse_command():
    parser = argparse.ArgumentParser()
    parser.add_argument("task", choices=(
        "list", "analyze", "combat-takeover", "combat-diff",
        "practice-spec", "practice-advisor-rebuild", "practice-advisor-reset", "verify-run",
    ))
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--run", type=Path)
    parser.add_argument("--run-limit", type=int, choices=(0, 20, 50), default=0,
                        help="List the newest completed runs before sidebar filters (0 = all)")
    parser.add_argument("--floor", type=int, default=0)
    parser.add_argument("--from-turn", type=int, default=1)
    parser.add_argument("--max-turns", type=int, default=0)
    parser.add_argument("--engine", choices=("spirenet", "aiow"), default="spirenet")
    parser.add_argument("--kind", choices=("room", "combat"), default="room")
    parser.add_argument("--post-room", action="store_true")
    parser.add_argument("--open-shop", action="store_true")
    parser.add_argument("--step", type=int, default=0)
    parser.add_argument("--target-seq", type=int, default=0)
    parser.add_argument("--attempt-id", default="")
    parser.add_argument("--advisor-session", default="")
    parser.add_argument("--advisor-serial", type=int, default=0)
    parser.add_argument("--review-source", default="")
    parser.add_argument("--review-category", default="")
    parser.add_argument("--label", default="")
    parser.add_argument("--advisor-host", default="127.0.0.1")
    parser.add_argument("--advisor-port", type=int, default=47800)
    parser.add_argument("--practice-game", default="")
    parser.add_argument("--live-episode", type=int, default=-1)
    parser.add_argument("--character", default="")
    parser.add_argument("--zero-prefix", action="store_true")
    parser.add_argument("--practice-history", action="store_true")
    parser.add_argument("--timeout", type=float, default=30.0)
    parser.add_argument("--progressive", action="store_true")
    parser.add_argument("--floor-preview", action="store_true")
    parser.add_argument("--preview", type=Path)
    parser.add_argument("--priority", type=Path)
    parser.add_argument("--refresh", action="store_true")
    parser.add_argument("--deep", help="Enumerate single-card targets of a review source, or * for the whole run")
    parser.add_argument("--desktop-replay", action="store_true")
    parser.add_argument("--cancel", type=Path)
    return parser, parser.parse_args()


# Each bridge command has its own Python process. Choose the search path before
# importing either generation's same-named modules. Spawned floor workers inherit it.
if __name__ == "__main__":
    parser, command = parse_command()
    command.source = None
    if command.run and command.task not in ("list", "practice-advisor-reset"):
        command.source = recordings.select(command.run)
        if command.source.engine == recordings.LEGACY:
            sys.path.insert(0, str(recordings.frozen_path()))


import combat_actions
import combat_diff
import combat_replay
import post_combat
import practice_spec
import practice_advisor
import review
import room_replay
import saved_reports

# Keep the frozen analyzer byte-for-byte intact. This entry point also runs as
# __mp_main__ in Windows floor workers with the selected analyzer on sys.path.
if review.HERE.name == "legacy_0143":
    review.SpireNetBackend = advisor_models.SpireNetBackend


def _old_custom_report(run, saved):
    # Earlier hosts rejected every custom checkpoint, even if the report had
    # recorded estimates and the current room replay revision.
    return run.get("is_custom_game") is True and saved is not None and saved.get("is_custom_game") is not True


def run_list(run_limit=0):
    index = recordings.Index(review.OUTPUT)
    runs = []
    characters = dict(review.CHARACTERS)
    for path in review.list_runs():
        try:
            record = review.read_json(path)
            if not isinstance(record, dict) or not isinstance(record.get("win"), bool):
                continue
            players = record.get("players") or [{}]
            if not isinstance(players, list) or not isinstance(players[0], dict):
                continue
            stats = players[0]
            raw = stats.get("character")
            role = review.char_key(raw)
            if role and role not in review.CHARACTERS:
                # Preserve mod IDs for filtering, shortening repeated prefixes only for display.
                role = str(raw).rsplit(".", 1)[-1]
                prefix, _, suffix = role.partition("-")
                characters[role] = review.asset_name(suffix if prefix == suffix else role)
            source = index.identify(path, record)
            captured = bool(source.engine)
            unsupported = combat_actions.unsupported_run_reason(record)
            available = captured and room_replay.available(record) and not unsupported
            refresh = available and source.engine == recordings.CURRENT and _old_custom_report(record, source.saved)
            aiow_saved = (source.engine == recordings.CURRENT and
                          recordings.aiow_report(review.OUTPUT / "reports", recordings.report_name(path)) is not None)
            outcome = "abandoned" if record.get("was_abandoned") else "won" if record.get("win") else "lost"
            runs.append({
                "path": str(path),
                "date": datetime.fromtimestamp(path.stat().st_mtime).strftime("%m-%d %H:%M"),
                "character": role,
                "title": f"{characters.get(role, '未知角色')}  A{record.get('ascension', '—')}",
                "outcome": outcome,
                "result": {"abandoned": "弃局", "won": "通关", "lost": "未通关"}[outcome],
                "captured": captured,
                "analysis_engine": source.engine,
                "saved_bucket": source.bucket,
                "saved_format": 0 if refresh else source.format,
                "aiow_saved_bucket": recordings.AIOW_BUCKET if aiow_saved else "",
                "aiow_saved_format": recordings.CURRENT_FORMAT if aiow_saved else 0,
                "replay_available": available,
                "unsupported_reason": unsupported or ("" if captured else recordings.UNKNOWN),
            })
            # Count only listed runs so a broken file never displaces a
            # completed run. Stop before inspecting any older reports.
            if run_limit and len(runs) >= run_limit:
                break
        except (OSError, ValueError, TypeError, RecursionError):
            continue
    return {"runs": runs, "characters": characters, "recording": review.review_ready(review.search_game()),
            "cache_format": saved_reports.FORMAT, "replay_revision": room_replay.REVISION}


def analyze_run(args, progress):
    from progressive import AnalysisCancelled

    def check_cancelled():
        marker = getattr(args, "cancel", None)
        if marker is not None and marker.exists():
            raise AnalysisCancelled()

    check_cancelled()
    run = {}
    if args.run.is_file():
        run = review.read_json(args.run)
        unsupported = combat_actions.unsupported_run_reason(run)
        if unsupported:
            raise RuntimeError(unsupported)
    source = getattr(args, "source", None)
    engine = source.engine if source else recordings.CURRENT
    legacy = engine == recordings.LEGACY
    use_aiow = getattr(args, "engine", "spirenet") == "aiow"
    if use_aiow and (engine != recordings.CURRENT or not source):
        raise RuntimeError("AIow 报告需要已确认的 0.15 录制。")

    def output_path():
        path = saved_reports.path_for(args.run)
        if use_aiow:
            return path.parent.parent / recordings.AIOW_BUCKET / path.name
        return path.parent.parent / recordings.BUCKET[engine] / path.name if source else path

    destination = output_path()
    if use_aiow:
        previous = recordings.aiow_report(review.OUTPUT / "reports", destination.name)
    else:
        previous = source.saved if source else saved_reports.load(destination)
    if previous:
        previous = dict(previous, from_cache=True)
    old_weights = not legacy and previous is not None and previous.get("cache_format") == 23
    old_custom = not legacy and _old_custom_report(run, previous)
    needs_replay = (not legacy and not use_aiow and previous is not None and args.progressive
                    and (old_weights or old_custom or previous.get("room_replay_revision") != room_replay.REVISION)
                    and room_replay.available(run))
    deep = getattr(args, "deep", None)
    if deep and old_custom:
        raise RuntimeError("请先重新分析这局自定义对局，再分析全部选牌。")
    if deep and old_weights:
        raise RuntimeError("请先重新分析本局，取得单张手牌的推荐权重，再分析全部选牌。")
    if previous is not None and not args.refresh and not needs_replay and not deep:
        progress("已读取本地分析…")
        return previous

    adapter = None
    if use_aiow:
        import aiow
        role = review.char_key((run.get("players") or [{}])[0].get("character"))
        adapter = aiow.discover(review.search_game(), role)
        if deep and (not previous or previous["report_model_hash"] != adapter.model_hash):
            raise RuntimeError("本机 AIow 与已保存的报告不一致，不能追加分析。请先重新生成该报告。")

    def identify(report):
        result = dict(report, analysis_engine=engine)
        if adapter is not None:
            result.update(report_engine="aiow", report_model_hash=adapter.model_hash,
                          report_run_hash=destination.stem)
        elif not legacy:
            result["report_engine"] = "spirenet"
        return result

    if legacy:
        progress("旧版录制 · 使用 0.14.3 分析…")
        folders = review.find_sessions(review.read_json(args.run), args.run, review.ADVISOR / "frames")
        expected = set(previous.get("sessions") or ()) if previous else set()
        if not folders or expected.difference(folder.name for folder in folders):
            raise RuntimeError("本局缺少旧版 Advisor 录制画面，无法重新分析。已有报告保持不变。")
        if deep and source.format != 22:
            raise RuntimeError("请先用 0.14.3 重新分析本局，再分析全部选牌。")

    if args.progressive:
        progress("正在打开录制文件…")
        from progressive import analyze

        focus = (0, "")
        checked = 0.0

        def priority():
            nonlocal focus, checked
            now = monotonic()
            if now - checked >= 0.06:
                checked = now
                try:
                    floor, _, source = args.priority.read_text(encoding="utf-8").strip().partition(" ")
                    if floor.isdecimal() and source:
                        focus = (int(floor), source)
                except OSError:
                    pass
            return focus

        def emit(report):
            if report is not previous:
                report = identify(report)
            for attempt in range(4):
                try:
                    review.write_json(args.preview, report, compact=True)
                    return
                except PermissionError:
                    if attempt == 3 and not args.preview.exists():
                        raise
                    sleep(0.02)

        if previous is not None:
            emit(previous)
        if deep == "*" or (deep and use_aiow):
            from target_review import expand
            data = expand(args.run, review.search_game(), previous, deep, progress, check_cancelled,
                          legacy=legacy, desktop=getattr(args, "desktop_replay", False),
                          **({"aiow_engine": adapter} if use_aiow else {}))
        elif deep:
            from progressive import deepen
            data = deepen(args.run, review.search_game(), previous, deep, progress, check_cancelled,
                          desktop=getattr(args, "desktop_replay", False))
        else:
            # Keep the saved result visible throughout an explicit refresh.
            options = {}
            if use_aiow:
                options["aiow_engine"] = adapter
            if not legacy and previous is None and getattr(args, "floor_preview", False):
                options["floor_preview"] = True
            data = analyze(args.run, review.search_game(), emit if previous is None else lambda _: None,
                           priority, progress, desktop=getattr(args, "desktop_replay", False),
                           check_cancelled=check_cancelled, **options)
    elif legacy or use_aiow:
        from progressive import analyze
        options = {"aiow_engine": adapter, "desktop": getattr(args, "desktop_replay", False)} if use_aiow else {}
        data = analyze(args.run, review.search_game(), lambda _: None, lambda: (0, ""), progress,
                       check_cancelled=check_cancelled, **options)
    else:
        data = review.build_report(args.run, mod=review.search_game(), progress=progress)

    check_cancelled()
    data = identify(data)
    if use_aiow:
        if aiow.discover(review.search_game(), role).model_hash != adapter.model_hash:
            raise RuntimeError("分析期间 AIow 文件发生变化，本次报告未保存。")
        if not recordings.aiow_decisions(data):
            raise RuntimeError("AIow 报告中的估值来源无法核对，本次报告未保存。")
        if not saved_reports.has_model_estimates(data) or data.get("replay_failure"):
            raise RuntimeError("AIow 未能完成重放，本次报告未保存。" + str(data.get("replay_failure") or ""))
    if not saved_reports.has_model_estimates(data):
        if previous is not None:
            raise RuntimeError("本次未取得新的模型估值，已保留原分析。")
        return data
    if data.get("replay_failure") and previous is not None:
        raise RuntimeError("房间重放失败，已保留原分析。")
    if previous is not None:
        # A temporary replay failure must not overwrite a more complete saved timeline.
        # A previously reconstructed input may now have an exact, reusable live result.
        def identity(row):
            if not legacy and row.get("combat_attempt") and row.get("combat_seq"):
                return row["combat_attempt"], row["combat_seq"]
            return row["id"]

        verified = {identity(row) for row in previous["decisions"] if row.get("reconstructed")}
        available = {identity(row) for row in data["decisions"] if row.get("reconstructed")
                     or (not legacy and row.get("combat_seq") and row.get("pwin") is not None)}
        if verified.difference(available):
            raise RuntimeError("本次未能验证全部补算步骤，已保留先前保存的报告。")
        if use_aiow:
            def compared(report):
                return {p["review_source"] for p in report["points"]
                        if p.get("review_kind") in ("choice", "route") and review.complete_alternatives(p)}

            if compared(previous) - compared(data):
                raise RuntimeError("本次未能核对原报告中的全部备选，已保留先前保存的 AIow 报告。")
    check_cancelled()
    try:
        if output_path() == destination:
            return saved_reports.save(destination, data)
        if use_aiow:
            raise RuntimeError("分析期间对局文件发生变化，本次 AIow 报告未保存。")
        data["warnings"].insert(0, "分析时对局文件发生变化，本次结果未保存。")
    except OSError as exc:
        if use_aiow:
            raise RuntimeError("无法写入本地 AIow 报告。请检查磁盘空间和文件权限。") from exc
        data["warnings"].insert(0, "本次分析无法保存到本地。")
    return data


def _resolve_vocab_dir(mod_dir: Path, engine_dir: Path, *, prefer_advisor: bool = False) -> Path:
    """Locate the SpireNet vocab directory across standard install.py and dev layouts.

    SpireHost defaults to replay-engine/host/vocab (copied & verified from SpireAdvisor at install time),
    while AdvisorEngine follows review.py and prefers mods/SpireAdvisor/vocab directly.
    """
    host_vocab = engine_dir / "host" / "vocab"
    advisor_mod = review.search_game()
    advisor_vocab = (advisor_mod / "vocab") if advisor_mod is not None else None
    candidates: list[Path] = []
    if prefer_advisor:
        if advisor_vocab is not None:
            candidates.append(advisor_vocab)
        candidates.append(host_vocab)
    else:
        candidates.append(host_vocab)
        if advisor_vocab is not None:
            candidates.append(advisor_vocab)
    candidates.append(mod_dir / "vocab")
    for cand in candidates:
        if cand.is_dir():
            return cand
    tried = "、".join(str(p) for p in candidates)
    raise RuntimeError(f"找不到 SpireNet 词表目录（已检查：{tried}）")


def _resolve_combat_engine(mod_dir: Path, engine_dir=None):
    """Locate dotnet, SpireHost.dll, game dir, and vocab dir from deployed mod or env."""
    engine_dir = engine_dir or room_replay.ENGINE
    dotnet = engine_dir / "dotnet" / "dotnet.exe"
    if not dotnet.is_file():
        dotnet_cfg = mod_dir / "bridge" / "dotnet.path"
        if dotnet_cfg.is_file():
            configured = Path(dotnet_cfg.read_text(encoding="utf-8-sig").strip())
            if configured.is_file():
                dotnet = configured
    if not dotnet.is_file():
        env_dotnet = os.environ.get("SPIRE_REVIEW_DOTNET")
        if env_dotnet and Path(env_dotnet).is_file():
            dotnet = Path(env_dotnet)
        else:
            found = shutil.which("dotnet")
            dotnet = Path(found) if found else Path("dotnet")
    host_dll = engine_dir / "host" / "SpireHost.dll"
    game_dir = engine_dir / "game"
    if not host_dll.is_file():
        raise RuntimeError(f"找不到战斗重放引擎：{host_dll}")
    vocab_dir = _resolve_vocab_dir(mod_dir, engine_dir)
    return dotnet, host_dll, game_dir, vocab_dir


def _load_combat_recording(run_path: Path):
    import run_journal
    run = review.read_json(run_path)
    unsupported = combat_actions.unsupported_run_reason(run)
    if unsupported:
        raise RuntimeError(unsupported)
    journal = run_journal.load(review.OUTPUT, run)
    archive = room_replay.archive_for(run)
    if archive is None:
        raise RuntimeError("本局缺少房间存档记录，无法进行战斗模型接管。")
    by_floor = journal.filter_combat(combat_actions.load(review.OUTPUT / "combat-actions.jsonl", run))
    return run, journal, archive, by_floor


def _load_combat_context(run_path: Path, floor: int, *, recording=None):
    run, journal, archive, by_floor = recording or _load_combat_recording(run_path)
    attempt = combat_actions.final_attempt(by_floor.get(floor) or [])
    if attempt is None:
        raise RuntimeError(f"第 {floor} 层缺少主线战斗操作，当前版本无法复盘该场战斗。")
    if (not attempt["end"] or type(attempt["end"].get("won")) is not bool
            or any(a.get("seq") != i or a.get("floor") != floor
                   for i, a in enumerate(attempt["actions"], 1))):
        raise RuntimeError(f"第 {floor} 层战斗结果或操作序号不完整，无法重放。")
    candidates = combat_replay.find_combat_checkpoint(archive, attempt["act"], floor,
                                                       journal=journal, attempt=attempt)
    if not candidates:
        raise RuntimeError(f"第 {floor} 层缺少主线中可核实的进房存档，无法重放战斗。")
    root = review.ADVISOR / "frames"
    entries = combat_replay.journal_entries(journal, root, floor)
    attempt = dict(attempt, _frame_entries=entries, _frame_files=combat_replay.index_frames(entries))
    attempt = combat_replay.prepare_queued_potions(attempt, root)
    return run, attempt, candidates[0]


def _resolve_model_ckpt(run: dict) -> tuple[Path, str, str]:
    role = review.char_key((run.get("players") or [{}])[0].get("character"))
    models = advisor_models.discover(review.search_game(), review.ADVISOR / "models")
    ckpt = advisor_models.choose(models, role)
    # A full digest also separates caches written before selection was pinned.
    return ckpt, ckpt.stem, combat_diff.file_sha256(ckpt)


def _extract_disabled_melted(save_path: Path, attempt: dict) -> list[dict]:
    """Identify melted wax relics whose runtime RelicStatus is Disabled for RestoreMeltedRelics.

    STS2 serializes IsWax/IsMelted inside relic props.bools, but does not persist transient
    RelicStatus.Disabled. When a live Advisor .bin frame is available for this combat, match
    upstream room_replay.disabled_melted_slots() by reading only melted wax relics whose
    STATUS is Disabled in the verified live frame.
    """
    try:
        save_data = review.read_json(save_path)
    except (OSError, ValueError):
        return []
    players = save_data.get("players") or []
    if len(players) != 1:
        return []
    relics = players[0].get("relics") or []
    melted_by_pos: dict[int, str] = {}
    for pos, relic in enumerate(relics):
        if not isinstance(relic, dict):
            continue
        is_wax = bool(relic.get("is_wax"))
        is_melted = bool(relic.get("is_melted"))
        props = relic.get("props")
        if isinstance(props, dict):
            for b in props.get("bools") or ():
                if not isinstance(b, dict):
                    continue
                name = b.get("name")
                if name == "IsWax" and b.get("value") is True:
                    is_wax = True
                elif name == "IsMelted" and b.get("value") is True:
                    is_melted = True
        if is_wax and is_melted:
            raw_id = str(relic.get("id") or "")
            entry = raw_id.split(".", 1)[-1] if "." in raw_id else raw_id
            if entry:
                melted_by_pos[pos] = entry
    if not melted_by_pos:
        return []

    # Prefer exact live Advisor .bin STATUS (matches upstream room_replay.disabled_melted_slots)
    frames_root = review.ADVISOR / "frames"
    for act in attempt.get("actions") or ():
        sess = str(act.get("session") or "")
        serial = int(act.get("serial") or 0)
        if not sess or serial <= 0:
            continue
        matches = combat_replay.frame_paths(frames_root, sess, serial, attempt.get("_frame_files"))
        if len(matches) != 1:
            continue
        try:
            from spire.proto import parse_frame
            from spire.schema import G, ItemZone, RelicCol, RelicFlag, Table
            frame = parse_frame(matches[0].read_bytes(), verify_hashes=True)
            if not frame.gvals[G.IN_COMBAT] or frame.gvals[G.TOTAL_FLOOR] != attempt["floor"]:
                continue
            rt = frame.table(int(Table.RELICS))
            mask = int(RelicFlag.WAX) | int(RelicFlag.MELTED)
            # RelicStatus.Disabled == 4 in STS2 enum:RelicStatus (0=None,1=?,2=Normal,3=Active,4=Disabled)
            disabled_positions = set()
            for row in rt:
                if (
                    int(row[int(RelicCol.ZONE)]) == int(ItemZone.OWNED)
                    and (int(row[int(RelicCol.FLAGS)]) & mask) == mask
                    and int(row[int(RelicCol.STATUS)]) == 4
                ):
                    disabled_positions.add(int(row[int(RelicCol.POS)]))
            return [{"pos": p, "id": melted_by_pos[p]} for p in sorted(melted_by_pos) if p in disabled_positions]
        except Exception:
            break

    # Without live Advisor .bin evidence, do not guess which melted wax relics have Status.Disabled.
    return []


def _load_advisor_engine(mod_dir: Path, ckpt: Path, expected_hash=None):
    vocab = _resolve_vocab_dir(mod_dir, room_replay.ENGINE, prefer_advisor=True)
    engine = advisor_models.load(ckpt, vocab)
    if expected_hash and advisor_models.weight_hash(engine.model.ckpt_path) != expected_hash:
        raise RuntimeError("战斗模型加载期间权重已更改，请重新分析。")
    return engine


def _create_combat_client(args, dotnet: Path, host_dll: Path, game_dir: Path, vocab_dir: Path):
    if getattr(args, "desktop_replay", False):
        import combat_desktop
        return combat_desktop.DesktopCombatReplayClient(dotnet, host_dll, game_dir, vocab_dir)
    return combat_replay.CombatReplayClient(dotnet, host_dll, game_dir, vocab_dir)


def _load_game_names():
    advisor = review.search_game()
    if advisor is None:
        return {}
    try:
        return review.game_choice_titles(advisor.parent.parent)
    except Exception:
        return {}


def _extract_event_choice_keys(run: dict, floor: int) -> list[str]:
    """Extract event option TextKeys for a floor from run.json map_point_history."""
    hist = [pt for act in (run.get("map_point_history") or []) if isinstance(act, list) for pt in act]
    if floor <= 0 or floor > len(hist):
        return []
    entry = hist[floor - 1]
    if not isinstance(entry, dict):
        return []
    keys: list[str] = []
    for ps in entry.get("player_stats") or ():
        if not isinstance(ps, dict):
            continue
        for ev in ps.get("event_choices") or ():
            if not isinstance(ev, dict):
                continue
            title = ev.get("title")
            if isinstance(title, dict) and title.get("key"):
                keys.append(str(title["key"]))
            elif isinstance(title, str) and title:
                keys.append(title)
    return keys


def _localize_target(tgt: str, names: dict) -> str:
    if not tgt:
        return ""
    char_cn = review.CHARACTERS.get(tgt.upper())
    if char_cn:
        return char_cn
    cn = review.model_title(names, "monster", tgt) or tgt
    # Strip unresolved dynamic placeholders like "实验体 #C{Count}" -> "实验体"
    cn = re.sub(r"\s*#?[A-Za-z]?\{[^}]+\}", "", cn).strip()
    return cn or tgt


def _build_enemy_slot_labels(turn_snaps: dict | None, turns: list[dict], names: dict) -> dict[tuple[str, str], str]:
    """Number duplicate enemy models (#1, #2, ...) by slot order; unique enemies stay unnumbered."""
    slots_by_model: dict[str, list[str]] = {}

    def register(model: str, slot: str):
        if not model or not slot:
            return
        lst = slots_by_model.setdefault(model, [])
        if slot not in lst:
            lst.append(slot)

    for snap in (turn_snaps or {}).values():
        if not isinstance(snap, dict):
            continue
        for e in snap.get("enemies") or ():
            if isinstance(e, dict):
                register(str(e.get("model") or ""), str(e.get("slot") or ""))

    for t in turns:
        if not isinstance(t, dict):
            continue
        for key in ("actions", "modelActions"):
            for a in t.get(key) or ():
                if isinstance(a, dict):
                    register(str(a.get("targetModel") or ""), str(a.get("targetSlot") or ""))
        for a in t.get("playerActions") or ():
            d = a.get("data") if isinstance(a, dict) else None
            if isinstance(d, dict):
                slot = str(d.get("targetSlot") or "")
                if not slot and d.get("targetCombatId") is not None:
                    slot = f"id:{d['targetCombatId']}"
                register(str(d.get("targetModel") or ""), slot)

    labels: dict[tuple[str, str], str] = {}
    for model, slots in slots_by_model.items():
        base = _localize_target(model, names)
        if len(slots) >= 2:
            for idx, slot in enumerate(slots, 1):
                labels[(model, slot)] = f"{base} #{idx}"
        elif len(slots) == 1:
            labels[(model, slots[0])] = base
    return labels


def _localize_action_list(actions: list[dict], names: dict, slot_labels: dict[tuple[str, str], str]):
    for a in actions:
        if not isinstance(a, dict):
            continue
        card = a.get("card") or ""
        if card:
            a["cardName"] = review.model_title(names, "card", card) or card
        pot = a.get("potion") or ""
        if pot:
            a["potionName"] = review.model_title(names, "potion", pot) or pot
        tgt = a.get("targetModel") or ""
        slot = a.get("targetSlot") or ""
        if tgt:
            a["targetName"] = slot_labels.get((tgt, slot)) or _localize_target(tgt, names)


def _localize_player_action_list(actions: list[dict], names: dict, slot_labels: dict[tuple[str, str], str]):
    for a in actions:
        if not isinstance(a, dict):
            continue
        d = a.get("data")
        if not isinstance(d, dict):
            continue
        card = d.get("cardId") or ""
        if card:
            d["cardName"] = review.model_title(names, "card", card) or card
        pot = d.get("potionId") or ""
        if pot:
            d["potionName"] = review.model_title(names, "potion", pot) or pot
        tgt = d.get("targetModel") or ""
        slot = str(d.get("targetSlot") or "")
        if not slot and d.get("targetCombatId") is not None:
            slot = f"id:{d['targetCombatId']}"
        if tgt:
            d["targetName"] = slot_labels.get((tgt, slot)) or _localize_target(tgt, names)


def _localize_combat_turns(turns: list[dict], names: dict, turn_snaps: dict | None = None):
    slot_labels = _build_enemy_slot_labels(turn_snaps, turns, names)
    for t in turns:
        if not isinstance(t, dict):
            continue
        _localize_action_list(t.get("actions") or [], names, slot_labels)
        _localize_action_list(t.get("modelActions") or [], names, slot_labels)
        _localize_player_action_list(t.get("playerActions") or [], names, slot_labels)


class BaselineError(RuntimeError):
    """The host finished normally, but the player's recording did not match."""


class CombatSession:
    """One run, serial requests. Keep verified replays and paired AI replies local to this worker."""

    # Serialized snapshots include all step frames. Bound growth even on long modded runs.
    BASELINE_LIMIT = 64 * 1024 * 1024

    def __init__(self, args, *, legacy=None):
        self.args = args
        self.legacy = legacy
        self.use_aiow = getattr(args, "engine", "spirenet") == "aiow"
        self.report_hash = getattr(args, "model_hash", None)
        if self.report_hash is not None and (not self.use_aiow or not re.fullmatch("[a-f0-9]{64}", self.report_hash)):
            raise ValueError("战斗模型与所选报告不符。")
        if self.use_aiow and legacy:
            raise ValueError("AIow 只支持 0.15 战斗录制。")
        self.api = legacy or sys.modules[__name__]
        self.mod = Path(__file__).resolve().parent.parent
        self.client = self.engine = self.resources = None
        self.baselines = OrderedDict()
        self.baseline_bytes = 0

    def close(self):
        client, self.client = self.client, None
        self.engine = self.resources = None
        self.baselines.clear()
        self.baseline_bytes = 0
        if client is not None:
            client.close()

    def check_cancelled(self):
        marker = getattr(self.args, "cancel", None)
        if marker is not None and marker.exists():
            from progressive import AnalysisCancelled
            raise AnalysisCancelled()

    def _inputs(self):
        self.check_cancelled()
        recording = (self.legacy._load_combat_context(self.args.run, self.args.floor)
                     if self.legacy else _load_combat_recording(self.args.run))
        paths = self.api._resolve_combat_engine(self.mod)
        if self.use_aiow:
            import aiow
            role = review.char_key(recording[0]["players"][0]["character"])
            # The report pins the model. Read its cache even after a workshop
            # update or uninstall. A miss may only run the exact saved model.
            if self.report_hash:
                adapter = None
                ckpt, name, model_hash = None, aiow.model_name(role), self.report_hash
            else:
                adapter = aiow.discover(review.search_game(), role)
                ckpt, name, model_hash = adapter.root, adapter.name, adapter.model_hash
        else:
            ckpt, name, model_hash = self.api._resolve_model_ckpt(recording[0])
        run_hash = combat_diff.file_sha256(self.args.run)
        resources = (run_hash, ckpt, model_hash, paths, room_replay.REVISION)
        if self.resources != resources:
            self.close()
            self.resources = resources
        if self.use_aiow and adapter is not None:
            self.engine = adapter
        return recording, name

    def _fight(self, recording, floor):
        run, attempt, save = (recording if self.legacy else
                              _load_combat_context(self.args.run, floor, recording=recording))
        run_hash, _, model_hash, _, revision = self.resources
        checkpoint = combat_diff.file_sha256(save)
        actions = combat_diff.actions_sha256(attempt["actions"])
        settlement = combat_diff.actions_sha256([attempt.get("begin") or {}, attempt.get("end") or {}])
        common = dict(run_hash=run_hash[:16], floor=floor, checkpoint_hash=checkpoint[:16],
                      action_prefix_hash=actions[:16], model_hash=model_hash, replay_revision=revision,
                      settlement=settlement[:16])
        if self.use_aiow:
            common.update(engine="aiow", attempt=attempt["attempt"])
        return attempt, save, common, (floor, attempt["attempt"], checkpoint, actions)

    @staticmethod
    def _identity(common, start, limit=0):
        fields = dict(common)
        settlement = fields.pop("settlement")
        engine = fields.pop("engine", None)
        attempt = fields.pop("attempt", None)
        identity = combat_diff.build_cache_identity(**fields, from_turn=start or 1,
                                                   max_turns=limit if start else 1,
                                                   mode="takeover" if start else "diff")
        if start == 1 and not limit:
            # Only AIow consumed transient relic fields in earlier reward inputs.
            identity.update(postCombat=2 if engine == "aiow" else 1, settlement=settlement)
        if engine == "aiow":
            identity.update(engine=engine, adapterRevision=1, attempt=attempt, settlement=settlement)
        return identity

    @staticmethod
    def _cached(identity, model_name):
        entry = combat_diff.load_cached(identity)
        result = entry.get("result") if entry else None
        if (not isinstance(result, dict) or result.get("ok") is not True
                or result.get("floor") != identity["floor"] or result.get("mode") != identity["mode"]
                or result.get("model") != model_name or result.get("modelHash") != identity["modelHash"]
                or not isinstance(result.get("turns"), list)):
            return None
        if identity.get("engine") == "aiow":
            from aiow_steps import valid_cached
            if not valid_cached(result, identity["attempt"]):
                return None
        elif result.get("engine") == "aiow":
            return None
        if identity["mode"] == "takeover":
            if result.get("fromTurn") != identity["fromTurn"] or result.get("maxTurns") != identity["maxTurns"]:
                return None
            if "postCombat" in identity and not post_combat.reusable(result.get("postCombat")):
                return None
        elif (result.get("totalTurns") != len(result["turns"])
              or not all(isinstance(t, dict) and t.get("ok") is True for t in result["turns"])):
            return None
        return dict(result, fromCache=True)

    def cached_fights(self, floors):
        """One pass over the run, journal, combat log and weights. Never simulate a cache miss."""
        recording, model_name = self._inputs()
        hits = []
        for floor in dict.fromkeys(floors):
            self.check_cancelled()
            try:
                _, _, common, _ = self._fight(recording, floor)
            except (OSError, ValueError, RuntimeError, KeyError, TypeError):
                # A cache lookup cannot establish that this task would succeed or fail.
                # Leave this floor queued for the regular path, which reports the exact error.
                continue
            for start in (1, 0):
                result = self._cached(self._identity(common, start), model_name)
                if result is not None:
                    hits.append(result)
        return hits

    def _verified_baseline(self, fight_key, attempt, save, options, refresh):
        key = (fight_key, json.dumps(options, sort_keys=True))
        raw, replies = self.baselines.pop(key, (None, None))
        if raw is not None:
            self.baseline_bytes -= len(raw) + (replies.size if replies else 0)
        if raw is None or refresh:
            # AIow needs the actual game objects before each action. A saved Advisor
            # observation alone cannot be used to reconstruct AIow's encoder input.
            if self.legacy or self.use_aiow:
                baseline, ms = self.client.run_baseline(save, attempt["actions"], capture_frames=True, **options)
            else:
                import combat_baseline
                baseline, ms = combat_baseline.run(self.client, save, attempt, refresh=refresh, **options)
            raw = replies = None
        else:
            # Keep callers from mutating the saved copy. Recheck the original evidence on every use.
            baseline, ms = json.loads(raw), 0.0
        self.check_cancelled()
        gate = combat_replay.verify_baseline(baseline, attempt=attempt,
                                             frames_root=review.ADVISOR / "frames", require_l3_match=bool(self.legacy))
        if not gate["ok"]:
            raise BaselineError(f"玩家基线校验失败：{gate['error']}")
        if raw is None:
            raw = json.dumps(baseline, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        return baseline, ms, key, raw, replies

    def _remember(self, key, raw, replies):
        if len(raw) > self.BASELINE_LIMIT:
            return
        if replies and (not replies.size or len(raw) + replies.size > self.BASELINE_LIMIT):
            replies = None
        size = len(raw) + (replies.size if replies else 0)
        while self.baseline_bytes + size > self.BASELINE_LIMIT:
            old, paired = self.baselines.popitem(last=False)[1]
            self.baseline_bytes -= len(old) + (paired.size if paired else 0)
        self.baselines[key] = raw, replies
        self.baseline_bytes += size

    def analyze(self, floor, start, progress, *, limit=0, refresh=False, inputs=None, on_player=None):
        recording, model_name = inputs or self._inputs()
        attempt, save, common, fight_key = self._fight(recording, floor)
        identity = self._identity(common, start, limit)
        if not refresh:
            cached = self._cached(identity, model_name)
            # Reuse a successful simulation for display. A newly generated
            # report must retry any incomplete player estimates.
            if cached is not None and not (on_player and any(
                    "estimateError" in hand for hand in cached.get("playerSteps", ()))):
                progress("已读取本地战斗缓存…")
                return cached

        self.check_cancelled()
        if self.use_aiow and self.report_hash:
            import aiow
            role = review.char_key(recording[0]["players"][0]["character"])
            engine = aiow.discover(review.search_game(), role)
            if engine.model_hash != self.report_hash:
                raise RuntimeError("本机 AIow 已变化，无法为旧报告补算。请重新生成 AIow 报告。")
            self.engine = engine
        elif self.engine is None:
            progress("正在加载模型与战斗存档…")
            self.engine = self.api._load_advisor_engine(self.mod, self.resources[1], self.resources[2])
        options = dict(event_choice_keys=self.api._extract_event_choice_keys(recording[0], floor),
                       disabled_melted=self.api._extract_disabled_melted(save, attempt))
        if self.use_aiow:
            options["aiow_config"] = self.engine.aiow_config
        self.check_cancelled()
        if self.client is None:
            self.client = self.api._create_combat_client(self.args, *self.resources[3])
        progress(f"正在校验第 {floor} 层玩家基线…")
        baseline, ms, key, raw, pending = self._verified_baseline(fight_key, attempt, save, options, refresh)
        self.check_cancelled()
        replies = None
        if self.use_aiow:
            import aiow_steps
            player_steps = aiow_steps.player_steps(baseline, attempt, self.engine, self.check_cancelled)
            # Both branches start from this same independently verified replay.
            # Give the report its hands before either simulation can fail.
            self._remember(key, raw, None)
            if on_player is not None:
                on_player(player_steps)
        elif not self.legacy and not refresh and not limit and start in (0, 1) and len(raw) < self.BASELINE_LIMIT:
            import combat_inference
            if pending and pending.mode != identity["mode"] and pending.model == model_name:
                replies, pending = pending, None
            else:
                replies = pending = combat_inference.Replies(identity["mode"], model_name, self.BASELINE_LIMIT - len(raw))
        if start == 0:
            if replies is not None:
                options["replies"] = replies
            payload = combat_diff.compare_verified_turns(
                save, attempt["actions"], self.client, self.engine, baseline, ms, **options,
                on_turn_done=lambda tr, done, total: progress(f"逐回合对比 {done}/{total} · 第 {tr['turn']} 回合…"),
                check_cancelled=self.check_cancelled,
            )
            if not payload.get("ok"):
                raise RuntimeError(f"逐回合战斗对比失败：{payload.get('error') or '未知错误'}")
            payload.pop("turnStartSnapshots", None)
        else:
            initial = None
            if start > 1 and not self.use_aiow:
                contexts = combat_replay.build_turn_contexts(self.engine, baseline.get("stepFrames") or [])
                initial = contexts.get(start)
                if initial is None:
                    raise RuntimeError(f"缺少第 {start} 回合推理上下文，无法执行中途接管。")
            progress(f"正在由模型从第 {start} 回合接管战斗…")
            engine = self.engine
            if replies is not None:
                engine = replies.takeover(self.engine, attempt=attempt, steps=baseline.get("stepFrames"),
                                          model_hash=identity["modelHash"])
            observed = (post_combat.Observations(engine, model_name)
                        if not self.use_aiow and "postCombat" in identity else None)
            if not self.legacy:
                options["player_frames"] = combat_replay.player_frame_index(baseline.get("stepFrames"))
            result, elapsed = self.client.run_takeover(
                save, attempt["actions"], observed or engine, from_turn=start, max_turns=limit, **options,
                initial_context=initial,
                on_heartbeat=lambda hb: progress(f"模型接管中 · 第 {hb.get('turn', '?')} 回合 ({hb.get('step', 0)} 步)…"),
                check_cancelled=self.check_cancelled,
            )
            if not result.get("ok"):
                raise RuntimeError(f"模型战斗接管失败：{result.get('error') or '未知错误'}")
            if self.use_aiow:
                aiow_steps.verify_branch(baseline, result, start)
            turns = result.get("turns") or []
            payload = dict(ok=True, fromTurn=start, maxTurns=limit, elapsedMs=round(elapsed, 1),
                           baselineMs=round(ms, 1), playerWon=bool(attempt.get("won")),
                           playerFinalHp=(baseline.get("finalSnapshot") or {}).get("hp"),
                           playerTurns=len(baseline.get("turnStartSnapshots") or {}),
                           modelEnded=bool(result.get("combatFinished")),
                           modelWon=result.get("combatWon"),
                           modelFinalHp=(result.get("finalSnapshot") or {}).get("hp"),
                           modelTurns=len(turns), modelSteps=int(result.get("modelSteps") or 0), turns=turns)
            if "postCombat" in identity:
                self.check_cancelled()
                try:
                    if self.use_aiow:
                        payload["postCombat"] = post_combat.compare_aiow(
                            recording[0], floor, attempt, recording[1], baseline, result)
                    else:
                        payload["postCombat"] = post_combat.compare(
                            recording[0], floor, attempt, None if self.legacy else recording[1],
                            baseline, result, observed)
                except Exception as exc:
                    # A missing reward observation must not discard the verified replay itself.
                    payload["postCombat"] = {"error": str(exc) or type(exc).__name__}
                if not payload["modelEnded"] or not post_combat.reusable(payload["postCombat"]):
                    pending = None
        self.api._localize_combat_turns(payload["turns"], self.api._load_game_names(), baseline.get("turnStartSnapshots"))
        payload.update(mode=identity["mode"], floor=floor, model=model_name,
                       modelHash=identity["modelHash"], fromCache=False)
        if self.use_aiow:
            if player_steps[-1]["pwin"] is not None and post_combat.reusable(payload.get("postCombat")):
                player_steps[-1]["afterPwin"] = payload["postCombat"]["player"]
            payload.update(engine="aiow", attempt=attempt["attempt"], playerSteps=player_steps)
        self.check_cancelled()
        combat_diff.save_cached(identity, payload, status="completed")
        if not self.use_aiow:
            self._remember(key, raw, pending)
        return payload


def run_combat_takeover_task(args, progress):
    with closing(CombatSession(args)) as session:
        return session.analyze(args.floor, max(1, int(args.from_turn)), progress,
                               limit=max(0, int(args.max_turns)), refresh=args.refresh)


def run_combat_diff_task(args, progress):
    with closing(CombatSession(args)) as session:
        return session.analyze(args.floor, 0, progress, refresh=args.refresh)


def verify_fight(client, attempt, save, event_keys, disabled, *, require_l3=True):
    baseline, elapsed = client.run_baseline(save, attempt["actions"], event_choice_keys=event_keys,
                                            disabled_melted=disabled, capture_frames=True)
    gate = combat_replay.verify_baseline(baseline, attempt=attempt, frames_root=review.ADVISOR / "frames",
                                         require_l3_match=require_l3)
    return baseline, elapsed, gate


def verify_run(args):
    """Read-only checks for Lab. Never load a model or contact a live Advisor."""
    import practice_verify

    recording = _load_combat_recording(args.run)
    run, plan, _, by_floor = recording
    backend = review.RecordingBackend(review.search_game())
    practice = practice_verify.verify_run(args.run, backend, max_combat_per_floor=0)
    fights = []
    mod = Path(__file__).resolve().parent.parent
    with closing(_create_combat_client(args, *_resolve_combat_engine(mod))) as client:
        for floor in sorted(set(plan.attempts) | set(by_floor)):
            result = {"floor": floor, "ok": False}
            fights.append(result)
            try:
                _, attempt, save = _load_combat_context(args.run, floor, recording=recording)
                result["attempt"] = attempt["attempt"]
                _, _, gate = verify_fight(client, attempt, save, _extract_event_choice_keys(run, floor),
                                          _extract_disabled_melted(save, attempt))
                result.update(gate)
            except (OSError, ValueError, RuntimeError, LookupError, TimeoutError) as exc:
                result["error"] = str(exc)
                client.close()
    return dict(schema=1, engine=recordings.CURRENT, runHash=combat_diff.file_sha256(args.run),
                practice=practice, fights=fights)


def main(parser, args):
    if getattr(args, "engine", "spirenet") == "aiow" and (
            args.task not in ("analyze", "combat-takeover", "combat-diff") or not args.source
            or args.source.engine != recordings.CURRENT):
        parser.error("AIow 报告只支持 0.15 录制。")
    combat_engine = sys.modules[__name__]
    if args.task in ("combat-takeover", "combat-diff") and args.source and args.source.engine == recordings.LEGACY:
        # Use the frozen checkpoint and frame rules as well as its replay client.
        import bridge as combat_engine
        # Frozen replay/cache rules, shared Advisor model boundary.
        combat_engine._resolve_model_ckpt = _resolve_model_ckpt
        combat_engine._load_advisor_engine = _load_advisor_engine
    if args.task == "analyze":
        if not args.run:
            parser.error("analyze requires --run")
        if args.deep and (not args.progressive or args.refresh):
            parser.error("--deep requires --progressive and excludes --refresh")
        if args.progressive and (args.preview is None or args.priority is None):
            parser.error("progressive analysis requires --preview and --priority")
        from progressive import AnalysisCancelled
        try:
            data = analyze_run(args, lambda message: print(message, flush=True))
        except AnalysisCancelled:
            # analyze() has already closed the replay worker before returning here.
            data = {"cancelled": True}
            print("已停止分析。", flush=True)
    elif args.task == "combat-takeover":
        if not args.run or args.floor <= 0:
            parser.error("combat-takeover requires --run and --floor")
        from progressive import AnalysisCancelled
        try:
            if args.source.engine == recordings.LEGACY and args.from_turn == 1 and args.max_turns == 0:
                # Single command, frozen analyzer and replay rules. Only the post-fight
                # observations and their versioned cache are new.
                with closing(CombatSession(args, legacy=combat_engine)) as session:
                    data = session.analyze(args.floor, 1, lambda message: print(message, flush=True),
                                           refresh=args.refresh)
            else:
                data = combat_engine.run_combat_takeover_task(args, lambda message: print(message, flush=True))
        except AnalysisCancelled:
            data = {"cancelled": True}
            print("已停止战斗接管。", flush=True)
    elif args.task == "combat-diff":
        if not args.run or args.floor <= 0:
            parser.error("combat-diff requires --run and --floor")
        from progressive import AnalysisCancelled
        try:
            data = combat_engine.run_combat_diff_task(args, lambda message: print(message, flush=True))
        except AnalysisCancelled:
            data = {"cancelled": True}
            print("已停止逐回合对比。", flush=True)
    elif args.task == "verify-run":
        if not args.run or args.source.engine != recordings.CURRENT:
            parser.error("verify-run 需要有 0.15 操作日志的已结算对局。")
        data = verify_run(args)
    elif args.task == "practice-spec":
        if not args.run or args.floor <= 0:
            parser.error("practice-spec requires --run and --floor")
        data = practice_spec.build_practice_spec(
            args.run,
            kind=args.kind,
            floor=args.floor,
            post_room=args.post_room,
            open_shop=args.open_shop,
            turn=args.from_turn,
            step=args.step,
            target_seq=args.target_seq,
            attempt_id=args.attempt_id,
            advisor_session=args.advisor_session,
            advisor_serial=args.advisor_serial,
            review_source=args.review_source,
            review_category=args.review_category,
            label=args.label,
        )
    elif args.task == "practice-advisor-rebuild":
        data = practice_advisor.rebuild_advisor_context(
            host=args.advisor_host,
            port=args.advisor_port,
            practice_game=args.practice_game,
            live_episode=args.live_episode,
            character=args.character,
            advisor_session=args.advisor_session,
            floor=args.floor,
            target_serial=args.advisor_serial,
            run_path=args.run,
            target_seq=args.target_seq,
            attempt_id=args.attempt_id,
            zero_prefix=args.zero_prefix,
            **({"recovery": json.load(sys.stdin)} if args.practice_history else {}),
            timeout_sec=args.timeout,
        )
    elif args.task == "practice-advisor-reset":
        data = practice_advisor.reset_practice_game(
            host=args.advisor_host,
            port=args.advisor_port,
            practice_game=args.practice_game,
            timeout_sec=min(args.timeout, 5.0),
        )
    else:
        data = run_list(args.run_limit)
    review.write_json(args.output, data, compact=True)


if __name__ == "__main__":
    main(parser, command)
