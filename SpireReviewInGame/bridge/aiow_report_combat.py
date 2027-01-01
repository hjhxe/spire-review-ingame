"""Build the combat part of a single-model report from verified AIow replays."""
from contextlib import closing
from itertools import groupby
from types import SimpleNamespace

import aiow_steps
import combat_ledger
import combat_observations
import combat_replay
import combat_steps
import post_combat
import review


def _recording(row):
    """Keep observations of clicks and inventory, never a live Advisor valuation."""
    row = dict(row)
    if row["combat"]:
        row.update(model="", pwin=None, predicted_hp=None, top=[])
        for key in ("model_hash", "action_after_pwin", "choice_before_pwin", "live_result", "_unmatched_result"):
            row.pop(key, None)
    return row


def _groups(plan, result, engine, start):
    """Reject a mismatched battle as a unit, before attaching any recommendations."""
    if (not result.get("ok") or result.get("floor") != plan.floor
            or result.get("mode") != ("takeover" if start else "diff")
            or result.get("modelHash") != engine.model_hash or result.get("model") != engine.name
            or result.get("engine") != "aiow" or result.get("attempt") != plan.attempt["attempt"]):
        raise ValueError("AIow 模型或实战记录不匹配")
    if start:
        end = plan.attempt["end"]
        if (result.get("fromTurn") != 1 or result.get("maxTurns") != 0
                or result.get("playerFinalHp") != end["hp"] or result.get("playerWon") != end["won"]):
            raise ValueError("AIow 实战结算与记录不匹配")
    return _player_groups(plan, result.get("playerSteps"))


def _player_groups(plan, steps):
    """Check the entire submitted sequence, independently of model success."""
    if not aiow_steps.valid_steps(steps):
        raise ValueError("AIow 的实战步骤不完整。")
    groups = [list(g) for _, g in groupby(steps, lambda hand: hand["seq"])]
    if len(groups) != len(plan.actions):
        raise ValueError("AIow 实战操作数与记录不匹配")
    for action, hands in zip(plan.actions, groups):
        combat_steps._validate_span(action, [hand["phase"] for hand in hands])
        for j, hand in enumerate(hands):
            if (hand["seq"] != action["seq"] or hand["turn"] != action["round"] or hand["substep"] != j
                    or type(hand.get("action")) is not int or hand["action"] < 0
                    or not isinstance(hand.get("before"), dict) or "hp" not in hand["before"]
                    or not all(isinstance(t, dict) and t.get("label") for t in hand["top"])):
                raise ValueError(f"AIow 第 {action['seq']} 个操作与实战记录不匹配")
    return groups


def _observations(plan, files, decoder):
    def render(row, frame, index):
        return dict(chosen=review.action_label(frame, index, decoder.schema, decoder.vocab(), plan.names), top=[])

    edits = combat_observations.classify(plan.attempt, plan.anchors, files, decoder, render)
    plan.auxiliary = {name: changed[0] for name, changed in edits.items()}


def _estimate(hand, engine):
    before = hand["before"]
    context = dict(before.get("context") or {})
    if hand.get("inventory") is not None:
        context["inventory"] = hand["inventory"]
    data = dict(hp=before["hp"], max_hp=before.get("max_hp"), context=context, predicted_hp=None)
    if "estimateError" in hand:
        return dict(data, model="", pwin=None, top=[], observation="estimate_failed",
                    replay_status=hand["estimateError"], incomplete_group=True)
    return dict(data, model=engine.name, model_hash=engine.model_hash, pwin=hand["pwin"], top=hand["top"])


def _choice(plan, ref, anchor, hands, engine):
    # Auto-closing pickers can have an extra recorded confirmation. It is
    # one submitted choice, so keep the confirmation id and the actual pick.
    last = hands[-1]
    ref, source = combat_steps._pick_before_confirmation(plan, ref, anchor, last) or (ref, anchor)
    for hand in reversed(hands[:-1]):
        ref = ref[0], ref[1] - 1
        prior = plan.anchors.get(ref)
        if not prior or ref in plan.by_key:
            break
        prior = plan.auxiliary.get(prior["id"], prior)
        if (prior.get("observation") or not prior.get("_picker") or prior["_picker"] != source.get("_picker")
                or prior["round"] != hand["turn"] or prior.get("_selected_count") != hand["substep"]
                or prior.get("_chosen_index") != hand["action"]):
            break
        plan.auxiliary[prior["id"]] = dict(prior, **_estimate(hand, engine))
    if source.get("_chosen_index") == last["action"] and source.get("_selected_count") == last["substep"]:
        return source.get("chosen")


def _resolve(plan, groups, engine, errors):
    for i, (action, hands) in enumerate(zip(plan.actions, groups)):
        for hand in hands:
            if "estimateError" in hand:
                errors.append(f"第 {plan.floor} 层第 {hand['turn']} 回合，战斗操作 {hand['seq']} "
                              f"已核实，本步无法估值（{hand['estimateError']}）。")
        step = hands[-1]
        ref = combat_ledger.key(action)
        anchor = plan.anchors.get(ref)
        first = plan.by_key[ref][0] == i
        row = plan._unvalued(i, "")
        for field in ("observation", "incomplete_group", "replay_status"):
            del row[field]
        row.update(_estimate(step, engine))
        if anchor:
            row.update(id=anchor["id"] if first else f"{anchor['id']}/action/{action['seq']}",
                       serial=anchor["serial"], step=anchor["step"], gold=anchor.get("gold"),
                       automatic=first and anchor["automatic"] and step["phase"] != "pick")
        chosen = next((t["label"] for t in step["top"] if t.get("played")), None)
        if action["verb"] == "choice_result":
            if first and anchor:
                picked = _choice(plan, ref, anchor, hands, engine)
                chosen = picked or chosen
            row["decision_verb"] = {"pick": "SELECT_CARD", "confirm": "CONFIRM_SELECTION",
                                    "empty": "SKIP"}[step["phase"]]
        if chosen:
            row["chosen"] = chosen
        if (i and action["verb"] == "use_potion" and plan.actions[i - 1]["verb"] == "choice_result"
                and ref == combat_ledger.key(plan.actions[i - 1]) and row.get("used_potion")):
            row.update(queued_execution=True, top=[], chosen=row["used_potion"] + "（排队生效）")
        plan.resolved[i] = row


def _reward(row, plan, outcome, engine):
    """A later reward or a different attempt cannot stand in for the initial offer."""
    end = plan.attempt["end"]
    if (not end["won"] or outcome["victory"] or outcome["attempt"] != plan.attempt["attempt"]
            or row["combat"] or row["kind"] != "REWARD" or row["floor"] != plan.floor
            or row["session"] != end.get("session") or type(end.get("serial")) is not int
            or row["serial"] != end["serial"] + 1
            or row["hp"] != end["hp"] or row["won"] != plan.won + 1 or row.get("pwin") is not None
            or row.get("incomplete_group") or row.get("observation") or row.get("choice_status") == "unverified"):
        return
    row.update(pwin=outcome["player"], model=engine.name, model_hash=engine.model_hash)


def complete(run_path, decisions, errors, mod, progress, *, check, ledger, journal, desktop,
             engine, entries_by_folder=None):
    import bridge

    rows = [_recording(r) for r in combat_steps._mainline_rows(decisions, ledger, journal)]
    plans = list(combat_steps._plans(ledger, rows, mod))
    if not plans:
        return rows
    files = combat_replay.index_frames(entries_by_folder or {})
    decoder = review.RecordingBackend(mod) if files else None
    outcomes, choice_starts = {}, {}
    args = SimpleNamespace(run=run_path, desktop_replay=desktop, engine="aiow")
    with closing(bridge.CombatSession(args)) as session:
        session.check_cancelled = check
        inputs = session._inputs()
        if session.resources[2] != engine.model_hash or inputs[1] != engine.name:
            raise RuntimeError("分析期间 AIow 模型已变化，请重新生成报告。")
        for number, plan in enumerate(plans, 1):
            check()
            if plan.invalid:
                continue
            if (inputs[0][3].get(plan.floor) or [None])[-1] != plan.attempt:
                plan.failures.update(dict.fromkeys(range(len(plan.actions)), "战斗主线记录已变化"))
                continue
            if decoder:
                try:
                    _observations(plan, files, decoder)
                except (OSError, ValueError, KeyError, TypeError, RuntimeError, IndexError) as exc:
                    errors.append(f"第 {plan.floor} 层无法核对选牌过程，保留实战提交（{exc}）。")
            groups = None

            def keep_player(steps):
                nonlocal groups
                if groups is None:
                    groups = _player_groups(plan, steps)

            for start, label in ((1, "整场接管"), (0, "逐回合对比")):
                check()
                progress(f"AIow 战斗 {number}/{len(plans)} · 第 {plan.floor} 层{label}…")
                try:
                    result = session.analyze(plan.floor, start, progress, inputs=inputs, on_player=keep_player)
                    verified = _groups(plan, result, engine, start)
                except Exception as exc:
                    errors.append(f"第 {plan.floor} 层 AIow {label}失败（{exc}）。")
                    continue
                # A complete, independently checked cache from the other mode
                # can be better than a new replay with a transient model error.
                # Keep a single verified timeline, never splice the two.
                if groups is None or all("estimateError" not in h for hands in verified for h in hands):
                    groups = verified
                if start:
                    outcome = result.get("postCombat")
                    if post_combat.reusable(outcome) and outcome["attempt"] == plan.attempt["attempt"]:
                        outcomes[plan.floor] = plan, outcome
                    else:
                        reason = outcome.get("error") if isinstance(outcome, dict) else None
                        errors.append(f"第 {plan.floor} 层 AIow 战后估值未核实（{reason or '结算不匹配'}）。")
            if groups:
                _resolve(plan, groups, engine, errors)
                for hands in groups:
                    if hands[0]["phase"] != "action":
                        choice_starts[plan.floor, hands[0]["seq"]] = (
                            hands[0]["pwin"] if all(h["pwin"] is not None for h in hands) else None)

    check()
    merged = combat_ledger.merge(rows, plans, errors)
    for i, row in enumerate(merged):
        if "combat_seq" not in row:
            continue
        if row.get("pwin") is not None:
            row["reconstructed"] = True
        key = row["floor"], row["combat_seq"]
        if key in choice_starts:
            row["choice_before_pwin"] = choice_starts[key]
        if row["floor"] in outcomes and i + 1 < len(merged):
            plan, outcome = outcomes[row["floor"]]
            if row["combat_seq"] == len(plan.actions):
                _reward(merged[i + 1], plan, outcome, engine)
    return merged
