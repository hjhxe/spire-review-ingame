"""Enrich the action ledger with live observations and verified, isolated replay steps."""
from __future__ import annotations

import base64
from collections import defaultdict
from contextlib import ExitStack

import combat_actions
import combat_baseline
import combat_diagnostics
import combat_ledger
from combat_ledger import key as _key
import combat_observations
import combat_replay
import review
import room_replay


def _validate_span(action, phases):
    """Match BuildChoicePicks, including empty selections and automatic closure."""
    if action["verb"] != "choice_result":
        valid = phases == ["action"]
    else:
        data = action.get("data") or {}
        picks = (data.get("combatCards") or data.get("canonicalCards")
                 or [i for i in data.get("indexes") or () if i >= 0])
        expected = ["pick"] * len(picks)
        if not expected:
            valid = phases == ["empty"]
        elif "queuedFromPick" in action:
            valid = phases == expected + ["confirm"]
        else:
            valid = phases in (expected, expected + ["confirm"])
    if not valid:
        raise ValueError(f"第 {action['seq']} 个操作的重放步骤不完整或重复")


def _validated_frames(baseline, attempt, root, decoder):
    """Bind all committed inputs, including those sharing an Advisor observation."""
    gate = combat_replay.verify_baseline(baseline, attempt=attempt, frames_root=root, require_l3_match=False)
    if not gate["ok"]:
        raise ValueError(gate["error"])
    return decode_verified_steps(baseline, attempt, decoder)


def decode_verified_steps(baseline, attempt, decoder):
    """Bind each step of an already verified player replay to its recorded action."""
    actions = attempt["actions"]
    steps = baseline.get("stepFrames") or []
    end = attempt.get("end") or {}
    if (end.get("hp") is None or type(end.get("won")) is not bool
            or (baseline.get("finalSnapshot") or {}).get("hp") != end["hp"]
            or baseline.get("combatWon") is not end["won"]
            or baseline.get("stepsConsumed") != len(actions) or baseline.get("stepMismatches")
            or baseline.get("stepsRecorded") != len(actions)
            or baseline.get("hostSteps") != len(steps)):
        raise ValueError("战斗结果、实战操作数或重放帧数不一致")
    schema = decoder.schema
    frames = []
    spans = []
    for seq, action in enumerate(actions, 1):
        start = len(frames)
        if action.get("seq") != seq or action.get("floor") != attempt["floor"]:
            raise ValueError(f"第 {seq} 个实战操作序号或楼层不符")
        while len(frames) < len(steps) and steps[len(frames)].get("seq") == seq:
            k = len(frames)
            step = steps[k]
            frame = decoder.decode(base64.b64decode(step["frame"], validate=True))
            idx = step["action"]
            if (step["step"] != k or step.get("substep") != k - start or step["turn"] != action["round"]
                    or not frame.gvals[schema.G.IN_COMBAT] or frame.gvals[schema.G.TOTAL_FLOOR] != attempt["floor"]
                    or frame.gvals[schema.G.COMBAT_ROUND] != action["round"]
                    or not 0 <= idx < frame.n_actions):
                raise ValueError(f"第 {seq} 个操作的重放顺序、楼层或回合不符")
            verb = schema.Verb(int(frame.table(schema.Table.ACTIONS)[idx][schema.ActionCol.VERB])).name
            phase = step.get("phase")
            if action["verb"] == "choice_result":
                allowed = {"pick": ("SELECT_CARD",), "confirm": ("CONFIRM_SELECTION",),
                           "empty": ("SKIP", "CONFIRM_SELECTION")}
                if frame.kind != schema.Kind.CARD_SELECT or verb not in allowed.get(phase, ()):
                    raise ValueError(f"第 {seq} 个操作的选牌阶段不符")
            elif verb != action["verb"].upper():
                raise ValueError(f"第 {seq} 个操作与重放动作不符")
            elif action.get("data") and verb in ("PLAY_CARD", "USE_POTION", "DISCARD_POTION"):
                observed = combat_ledger.observed_input(frame, idx, schema, decoder.vocab())
                if not combat_ledger.matches(action, {"_observed_input": observed}):
                    raise ValueError(f"第 {seq} 个操作的卡牌、药水或目标与日志不符")
            frames.append(frame)
        span = range(start, len(frames))
        _validate_span(action, [steps[k].get("phase") for k in span])
        spans.append(span)
    if len(frames) != len(steps):
        raise ValueError("存在没有对应实战操作的重放步骤")
    return frames, spans


def _selection_start(action, step, frame, anchor, anchors, files, decoder):
    """The ledger writes choice_result on completion, the host captures before the pick."""
    session, serial = _key(action)
    end = anchors.get((session, serial))
    if not end or not end["automatic"] or end["kind"] != "CARDSELECT":
        return None
    start = anchors.get((session, serial - 1))
    if (not start or start["automatic"] or start["kind"] != "CARDSELECT"
            or start["serial"] <= anchor["serial"]
            or start["floor"] != anchor["floor"] or end["floor"] != anchor["floor"]
            or start["round"] != action["round"] or end["round"] != action["round"]
            or start.get("decision_verb") != "SELECT_CARD" or start.get("_chosen_index") != step["action"]):
        return None
    # Only a single pick followed by an automatic confirmation can use this boundary.
    s = decoder.schema
    confirm = decoder.decode(files[session, serial].read_bytes())
    g = s.G
    if (frame.kind != s.Kind.CARD_SELECT or confirm.kind != frame.kind
            or any(frame.gvals[k] != confirm.gvals[k] for k in
                   (g.IN_COMBAT, g.TOTAL_FLOOR, g.COMBAT_ROUND, g.KIND_SUB, g.SEL_MIN, g.SEL_MAX))
            or (frame.gvals[g.SEL_COUNT], frame.gvals[g.SEL_MAX], confirm.gvals[g.SEL_COUNT]) != (0, 1, 1)
            or confirm.n_actions != 1
            or confirm.table(s.Table.ACTIONS)[0][s.ActionCol.VERB] != s.Verb.CONFIRM_SELECTION):
        return None
    return files.get((session, start["serial"]))


def _end_relic_verified(attempt, baseline):
    recorded = ((attempt.get("end") or {}).get("relicEvidence") or {}).get("digest")
    replayed = ((baseline.get("finalSnapshot") or {}).get("relicEvidence") or {}).get("digest")
    return bool(recorded and recorded == replayed)


def verify_gap_boundary(action, frame, row, path):
    """An adjacent observation proves the gap only on exact body equality."""
    if (path is None or row["round"] != action["round"] or len(frame.payload) <= 64
            or frame.payload[64:] != path.read_bytes()[64:]):
        raise ValueError("缺失操作相邻的局面与实战不一致")


def _verify_gap(plan, offsets, frames, spans, files, baseline):
    """Diagnostic only. Explain why an older review would have rejected this gap."""
    first, right = offsets[0], offsets[-1] + 1
    if any(len(spans[i]) != 1 or "queuedFromPick" in plan.actions[i] for i in offsets):
        raise ValueError("选牌或排队操作缺少独立的决策边界")
    if first == 0 and right == len(plan.actions):
        raise ValueError("本场没有可核对的实战画面")
    if right == len(plan.actions) and not _end_relic_verified(plan.attempt, baseline):
        raise ValueError("末手缺少可核对的战斗结束证据")
    models = set()
    for i in (right, first - 1):
        if i < 0 or i >= len(plan.actions):
            continue
        # A shared serial describes the first input, never the last one.
        ref = _key(plan.actions[i])
        i = plan.by_key[ref][0]
        row = plan.anchors[ref]
        k = spans[i][-1]
        verify_gap_boundary(plan.actions[i], frames[k], row, files.get(ref))
        if row.get("model") and row["model"] != review.RECORDED_MODEL:
            models.add(row["model"])
    if len(models) != 1:
        raise ValueError("无法核实相邻实战画面的估值模型")
    return models.pop()


def _verify_group(offsets, frames, actions, anchor, files, *, anchors, steps, spans, decoder,
                  end_relic_verified=False):
    """Diagnostic only. This observation check never establishes whether the game replay worked."""
    if offsets != list(range(offsets[0], offsets[-1] + 1)):
        raise ValueError("同一画面的操作顺序不连续")
    left, right = offsets[0], offsets[-1] + 1
    if anchor.get("automatic"):
        k = spans[left][-1]
        # An auto scan is a peek, not a choice. Only accept the unique legal
        # input verified by the host, followed by a separately committed action.
        if (len(offsets) < 2 or frames[k].n_actions != 1 or steps[k]["action"] != 0
                or ("queuedFromPick" in actions[left] and steps[k]["phase"] != "confirm")):
            raise ValueError("自动画面没有唯一可核对的操作")
    # Verify the next observation first: a temporary relic counter difference at
    # the start needs exact convergence, never another tolerated difference.
    converged = False
    for i in (right, left):
        if i == len(actions):
            continue  # outcome, count and HP already verified
        session, serial = _key(actions[i])
        span = spans[i]
        if i == right and len(span) > 1:
            serial -= len(span) - 1
            if serial <= anchor["serial"]:
                raise ValueError("选牌起点与连续操作重叠")
        k = span[-1] if i == left else span[0]
        path = files.get((session, serial))
        if session != anchor["session"] or path is None:
            raise ValueError("连续操作缺少同一会话的起止画面")
        host, recorded = frames[k].payload, path.read_bytes()
        if (i == right and host[64:] != recorded[64:] and len(span) == 1
                and actions[i]["verb"] == "choice_result"):
            start = _selection_start(actions[i], steps[k], frames[k], anchor, anchors, files, decoder)
            if start is not None:
                recorded = start.read_bytes()
                serial -= 1
        if not combat_replay.verified_combat_frame(
                host, recorded, next_match=converged,
                end_relic_verified=right == len(actions) and end_relic_verified):
            raise ValueError("连续操作前后的局面与实战不一致")
        if i == right:
            converged = serial == anchor["serial"] + 1 and host[64:] == recorded[64:]


def _render(decoder, folder, serial, frame, step, result, character):
    """Use exactly the same action labels, target grouping and ranking as normal review."""
    decoder.records[folder.name, serial] = result
    kind = review.kind_key(decoder.schema.Kind(int(frame.kind)).name)
    prepared = [(serial, kind, False, frame, {}, step["action"])]
    errors = []
    row, _ = next(review.scan_frames(folder, [], decoder, {}, character, errors, prepared=prepared))
    if errors or not row["chosen"] or row["pwin"] is None:
        raise ValueError("未取得可靠的操作或胜率")
    return row


def _peek_steps(actions, frames, spans, anchors, groups, steps):
    """History follows committed choices, not the display lag of a counter."""
    peeks = set()
    for i, action in enumerate(actions):
        key = _key(action)
        offsets = groups.get(key)
        if offsets and i != offsets[0]:
            continue
        if offsets and len(offsets) > 1 and "queuedFromPick" in action:
            peeks.add(spans[offsets[1]][0])
        # The host may contain only the manual pick, not the auto confirmation.
        k = spans[i][-1]
        if (anchors.get(key, {}).get("automatic") and frames[k].n_actions == 1
                and steps[k].get("phase") != "pick"):
            peeks.add(k)
    return peeks


def _infer_step(name, seq, serial, model, k, frames, steps, contexts, backend, decoder, folder, character, peek=False):
    frame = frames[k]
    try:
        previous = combat_replay.install_context(backend.engine, name, contexts[k])
        result = backend.evaluate(frame, frame.payload, name, seq, previous, peek, character)
    finally:
        combat_replay.cleanup_context(backend.engine, name)
    if not result.get("model") or result["model"] != model:
        raise ValueError("补算模型与实战估值不一致")
    row = _render(decoder, folder, serial, frame, steps[k], result, character)
    row.update(id=name, combat_seq=seq, reconstructed=True)
    return row


def _reuse(plan, pos, anchor, frame, step, model, decoder, folder, character):
    """For a matching observation, reuse the estimate but bind the actual host input."""
    if (not anchor or anchor.get("model") != model or anchor.get("pwin") is None
            or anchor.get("round") != step["turn"]):
        return None
    row = plan.resolved.get(pos) if pos is not None else anchor
    if row and row.get("chosen") and (row.get("_chosen_index") == step["action"] or
                (row["automatic"] and frame.n_actions == 1)):
        return row
    if anchor.get("automatic") and frame.n_actions == 1 and step["action"] == 0:
        schema = decoder.schema
        name = review.action_label(frame, 0, schema, decoder.vocab(), plan.names)
        verb = frame.table(schema.Table.ACTIONS)[0][schema.ActionCol.VERB]
        return dict(anchor, chosen=f"{name}（唯一可选）", decision_verb=schema.Verb(int(verb)).name, top=[])
    result = anchor.get("_unmatched_result")
    if result:
        row = _render(decoder, folder, anchor["serial"], frame, step, result, character)
        return dict(anchor, chosen=row["chosen"], top=row["top"], decision_verb=row["decision_verb"],
                    _observed_input=row.get("_observed_input", {}), _chosen_index=step["action"],
                    verified_action=True, **{k: row[k] for k in ("used_potion", "identical_card") if k in row})
    return None


def load_ledger(run, errors):
    try:
        return combat_actions.load(review.OUTPUT / "combat-actions.jsonl", run)
    except (OSError, ValueError, TypeError, OverflowError) as exc:
        errors.append(f"无法读取战斗操作，已保留原逐手记录（{exc}）。")
        return {}


def bind_inputs(journal, combat_log, recording):
    """Index only the committed attempt, after loading the selected branch."""
    journal.combat_inputs = defaultdict(list)
    journal.combat_vocab = recording.vocab()
    for attempts in combat_log.values():
        attempt = combat_actions.final_attempt(attempts)
        if attempt is None:
            continue
        start = journal.order["combat_begin", attempt["attempt"]]
        for action in attempt["actions"]:
            key = _key(action)
            # A fast first play can still refer to a previous room. A zero
            # serial has no independent observation and must await replay.
            if key in journal.frames and journal.order[key] > start:
                journal.combat_inputs[key].append(action)


def recorded_action(journal, key, frame, actual, chosen):
    """Replace the recorded row only after verifying the source, target and pre-state."""
    from journal_bind import match_combat_input

    actions = getattr(journal, "combat_inputs", {}).get(key)
    if not actions:
        return actual, chosen
    # The floor worker initializes its own official schema. Python modules
    # cannot be serialized into the Windows spawn context.
    from spire import schema
    if frame.kind != schema.Kind.COMBAT:
        return actual, chosen
    # No distinct per-play observations are available in a shared group.
    # Bind the first input once the replay has established its actual pre-state.
    picked = (match_combat_input(actions[0], frame, schema, journal.combat_vocab)
              if len(actions) == 1 else None)
    log = dict(actual)
    if picked != chosen:
        log.pop("chosen_label", None)
    if picked is None:
        log.pop("chosen", None)
        return log, -1
    if chosen >= 0 and picked != chosen:
        journal.conflicts.add(key)
    log["chosen"] = picked
    return log, picked


def _plans(ledger, rows, mod):
    names = review.game_choice_titles(mod.parent.parent) if mod else {}
    for attempts in ledger.values():
        if attempts and attempts[-1]["actions"]:
            plan = combat_ledger.Plan(attempts, rows, names)
            plan.bind()
            yield plan


def _mainline_rows(rows, ledger, journal):
    if journal is None:
        return rows
    from run_journal import identity

    covered = {floor for floor, attempts in ledger.items() if attempts and attempts[-1]["actions"]}
    observed = {r["floor"] for r in rows if r["combat"]}
    missing = (set(journal.attempts) | observed) - covered
    for floor in sorted(missing):
        journal.warn(f"第 {floor} 层缺少主线战斗操作，当前版本无法复盘该场战斗。")
    retained = [r for r in rows if not r["combat"] or r["floor"] in covered]
    if covered - observed:
        # With the entire fight unobserved, merge() would otherwise insert
        # the block after its rewards. A zero-serial marker locates the block
        # without creating an observation or supplying any model input.
        captures = {identity(e): e["_capture"] + .5 for e in journal.actions}
        for floor in sorted(covered - observed):
            attempt = ledger[floor][-1]["attempt"]
            start = journal.order["combat_begin", attempt]
            for i, row in enumerate(retained):
                if row["floor"] != floor:
                    continue
                position = journal.order.get(_key(row), captures.get(row.get("journal_id"), -1))
                if position > start:
                    retained.insert(i, dict(floor=floor, combat=True, id=f"begin/{attempt}", session="", serial=0))
                    break
    return retained


def preview(ledger, rows, mod, *, journal=None):
    """Use the same identities and ordering while the model is still loading."""
    rows = _mainline_rows(rows, ledger, journal)
    return combat_ledger.merge(rows, _plans(ledger, rows, mod), [], preview=True) if ledger else rows


def _observation_notes(plan, attempt, groups, gaps, baseline, frames, spans, files, decoder):
    """Keep the old rejection reasons for investigation, never for gating estimates."""
    notes = []
    for key, offsets in groups.items():
        try:
            _verify_group(offsets, frames, attempt["actions"], plan.anchors[key], files,
                          anchors=plan.anchors, steps=baseline["stepFrames"], spans=spans, decoder=decoder,
                          end_relic_verified=_end_relic_verified(attempt, baseline))
        except Exception as exc:
            notes.append((offsets, str(exc) if isinstance(exc, ValueError) else "连续操作快照不可用"))
    for offsets in gaps:
        try:
            _verify_gap(plan, offsets, frames, spans, files, baseline)
        except Exception as exc:
            notes.append((offsets, str(exc) if isinstance(exc, ValueError) else "相邻快照不可用"))
    return notes


def _pick_before_confirmation(plan, ref, anchor, step):
    """The host can finish on the last pick while the ledger references the following confirmation."""
    if step.get("phase") != "pick" or anchor.get("kind") != "CARDSELECT":
        return None
    previous = ref[0], ref[1] - 1
    pick = plan.anchors.get(previous)
    if not pick or previous in plan.by_key or pick.get("kind") != "CARDSELECT":
        return None
    pick = plan.auxiliary.get(pick["id"], pick)
    if (pick.get("observation") or pick.get("_picker") != anchor.get("_picker")
            or pick.get("round") != step["turn"] or pick.get("_selected_count") != step["substep"]
            or anchor.get("_selected_count") != step["substep"] + 1):
        return None
    # Keep the committed id/serial for practice and the ledger. The adjacent
    # scan describes the very same click, not another action in the timeline.
    plan.consumed.add(pick["id"])
    return previous, pick


def _resolve(plan, attempt, groups, gaps, baseline, frames, spans, files, folders,
             backend, decoder, character, check, model):
    """Choose one estimate for each committed input, even without any usable observation."""
    actions, steps = attempt["actions"], baseline["stepFrames"]
    notes = _observation_notes(plan, attempt, groups, gaps, baseline, frames, spans, files, decoder)
    peeks = _peek_steps(actions, frames, spans, plan.anchors, groups, steps)
    pending = {}
    comparisons = {}
    folder = folders.get(plan.session) or review.ADVISOR / "frames" / plan.session
    for i, action in enumerate(actions):
        check()
        ref = _key(action)
        anchor = plan.anchors.get(ref)
        # One observation can only describe the first input of a shared group.
        first = plan.by_key[ref][0] == i
        k = spans[i][-1]
        frame, step = frames[k], steps[k]
        reason = detail = None
        if first and anchor:
            try:
                pick = _pick_before_confirmation(plan, ref, anchor, step)
                observed, source = pick or (ref, anchor)
                if pick:
                    comparisons[i] = (anchor["serial"], "选牌起点与确认画面不同")
                raw = files[observed].read_bytes()
                if raw[12:20] == frame.payload[12:20] and raw[64:] == frame.payload[64:]:
                    row = _reuse(plan, None if pick else i, source, frame, step, model, decoder, folder, character)
                    if row and combat_ledger.matches(action, row):
                        plan.resolved[i] = dict(row, id=anchor["id"], serial=anchor["serial"]) if pick else row
                        continue
                    reason = "实战估值或选择记录不可复用"
                else:
                    reason = "实战快照与重放局面不同"
                    detail = combat_diagnostics.describe(frame, raw, decoder)
                    comparisons[i] = (observed[1], detail)
            except Exception:
                reason = "实战快照或估值不可用"
        elif not anchor:
            reason = "缺少独立实战快照"

        # A stale live value must never survive failure of the replacement estimate.
        plan.resolved.pop(i, None)
        name = (anchor["id"] if first else f"{anchor['id']}/action/{action['seq']}") if anchor else plan.identity(i)
        pending[i] = (k, name, anchor["serial"] if anchor else 0, reason, detail)

    contexts = combat_replay.build_turn_contexts(
        backend.engine, steps, capture_steps={v[0] for v in pending.values()}, peek_steps=peeks) if pending else {}
    for i, (k, name, serial, reason, detail) in pending.items():
        check()
        a = actions[i]
        try:
            row = _infer_step(name, a["seq"], serial, model, k, frames, steps, contexts,
                              backend, decoder, folder, character, k in peeks)
            if row.get("pwin") is None or not combat_ledger.matches(a, row):
                raise ValueError("重放动作与实战操作不一致")
            row.update(won=plan.won, automatic=k in peeks)
            if i and "queuedFromPick" in actions[i - 1] and a["verb"] == "use_potion":
                row.update(queued_execution=True, top=[], chosen=row["used_potion"] + "（排队生效）")
            plan.resolved[i] = row
        except Exception as exc:
            plan.failures[i] = str(exc)
        if reason:
            combat_diagnostics.record(attempt, "逐手估值", [a["seq"]], reason,
                                      "按重放局面估值成功" if i in plan.resolved else "模型估值失败",
                                      detail=detail)
    for offsets, reason in notes:
        right = offsets[-1] + 1
        serial, detail = comparisons.get(right, comparisons.get(offsets[0], (None, None)))
        resolved = all(i in plan.resolved for i in offsets)
        combat_diagnostics.record(attempt, "连续操作", [actions[i]["seq"] for i in offsets], reason,
                                  "已按重放顺序取得逐手估值" if resolved else "有操作未取得估值",
                                  serial=serial, detail=detail)


def complete(run, rows, errors, mod, advisor, sessions, character, progress, *, backend=None,
             desktop=False, replay_dir=None, check=lambda: None, ledger=None, journal=None,
             entries_by_folder=None):
    """Replay each committed battle first. Observations can save inference, never veto it."""
    import bridge

    if ledger is None:
        ledger = load_ledger(run, errors)
        if journal is not None:
            ledger = journal.filter_combat(ledger)
    rows = _mainline_rows(rows, ledger, journal)
    plans = list(_plans(ledger, rows, mod))
    if not plans:
        return rows
    folders = {s.name: s for s in sessions}
    if entries_by_folder is None:
        entries_by_folder = {f.name: (journal.entries(f) if journal is not None else review.frame_files(f))
                             for f in sessions}
    files = combat_replay.index_frames(entries_by_folder)
    client = decoder = None
    archive = room_replay.archive_for(run)
    with ExitStack() as stack:
        for plan in plans:
            check()
            floor, attempt, anchors = plan.floor, plan.attempt, plan.anchors
            if plan.invalid or not mod:
                continue
            for action in plan.actions:
                if _key(action) in getattr(journal, "conflicts", ()):
                    combat_diagnostics.record(attempt, "逐手估值", [action["seq"]], "Advisor 识别的操作与游戏提交不同",
                                              "使用战斗操作日志中的实选")
            try:
                if decoder is None:
                    decoder = review.RecordingBackend(mod)

                def render_pick(row, frame, idx):
                    return _render(decoder, folders[row["session"]], row["serial"], frame, {"action": idx},
                                   row.get("_unmatched_result") or {}, character)

                edits = combat_observations.classify(attempt, anchors, files, decoder, render_pick)
                plan.auxiliary = {name: changed[0] for name, changed in edits.items()}
            except (OSError, ValueError, KeyError, TypeError, RuntimeError, IndexError) as exc:
                if decoder is None:
                    errors.append(f"第 {floor} 层无法读取重放局面（{exc}）。")
                    continue
                combat_diagnostics.record(attempt, "选牌", [], "无法还原选牌观测", "继续使用战斗操作日志")
            try:
                groups = plan.anchored_gaps()
                gaps = list(plan.gaps())
                if not groups and not gaps and journal is None:
                    continue
                if not archive or not room_replay.available(run, replay_dir):
                    raise ValueError("缺少存档或重放引擎")
                if journal is None:
                    raise ValueError("缺少主线操作日志，无法核对战斗存档")
                attempt = combat_replay.prepare_queued_potions(dict(attempt, _frame_files=files), advisor / "frames")
                candidates = combat_replay.find_combat_checkpoint(archive, attempt["act"], floor,
                                                                  journal=journal, attempt=attempt)
                if not candidates:
                    raise ValueError("缺少主线中可核实的进房存档")
                if backend is None:
                    backend = review.SpireNetBackend(mod, advisor / "models")
                engine = backend.prepare(character)
                progress(f"正在核对第 {floor} 层战斗操作…")
                if client is None:
                    config = bridge._resolve_combat_engine(review.HERE.parent, replay_dir)
                    if desktop:
                        from combat_desktop import DesktopCombatReplayClient
                        worker = DesktopCombatReplayClient(*config)
                    else:
                        worker = combat_replay.CombatReplayClient(*config)
                    stack.callback(worker.close)
                    client = worker
                for save in candidates:
                    check()
                    baseline, _ = combat_baseline.run(
                        client, save, attempt, flags=int(engine.model.reset_flags),
                        event_choice_keys=bridge._extract_event_choice_keys(run, floor),
                        disabled_melted=bridge._extract_disabled_melted(save, attempt))
                    try:
                        frames, spans = _validated_frames(baseline, attempt, advisor / "frames", decoder)
                        break
                    except ValueError:
                        if save == candidates[-1]:
                            raise
                _resolve(plan, attempt, groups, gaps, baseline, frames, spans, files, folders,
                         backend, decoder, character, check, engine.model.ckpt_path.stem)
            except Exception as exc:
                missing = set(range(len(plan.actions))) - plan.resolved.keys()
                plan.failures.update(dict.fromkeys(missing, str(exc)))
                if not missing:
                    errors.append(f"第 {floor} 层战斗重放失败，已保留原逐手记录（{exc}）。")
    return combat_ledger.merge(rows, plans, errors)
