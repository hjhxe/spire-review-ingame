"""Bind AIow decisions to the verified 0.15 combat timeline, never to Net replies."""
import base64
import hashlib

import aiow
import combat_diff
import combat_replay
import combat_steps
import review


def verify_branch(baseline, result, start):
    """The branch must actually start at the requested point on the player's line."""
    if not result.get("ok"):
        raise RuntimeError(result.get("error") or "AIow 未完成战斗重放。")
    turns = result.get("turns") or []
    count = sum(len(t.get("actions") or []) for t in turns)
    if (not turns or turns[0]["turn"] != start or not count
            or count != result.get("modelSteps") or count != result.get("aiowObservedSteps")):
        raise ValueError("AIow 接手回合或操作数与重放不符。")
    if start == 1:
        expected = baseline.get("openingDigest")
    else:
        first = next((s for s in baseline["stepFrames"] if s["turn"] == start), None)
        if first is None:
            raise ValueError(f"实战没有第 {start} 回合。")
        # The host numbers its interactive requests separately. Compare the game
        # tables, including legal actions, using the host's openingDigest rule.
        raw = base64.b64decode(first["frame"], validate=True)
        expected = hashlib.sha256(raw[64:]).hexdigest().upper()
    if not expected or expected != result.get("aiowOpeningDigest"):
        raise ValueError(f"AIow 第 {start} 回合的起始局面与实战重放不符。")


def player_steps(baseline, attempt, engine, check_cancelled):
    decoder = review.RecordingBackend(engine.advisor)
    frames, spans = combat_steps.decode_verified_steps(baseline, attempt, decoder)
    source = baseline["stepFrames"]
    if not source or [s["action"] for s in source] != baseline.get("resolvedHostActions"):
        raise ValueError("AIow 实战操作序列与重放不符。")
    names = review.game_choice_titles(engine.advisor.parent.parent)
    vocab = decoder.vocab()
    steps = []
    for span in spans:
        for i in span:
            check_cancelled()
            step, frame = source[i], frames[i]
            hand = {k: step[k] for k in ("turn", "seq", "step", "substep", "phase", "action")}
            combat_replay.attach_step_context(hand, frame, decoder.schema, vocab, names)
            hand.update(pwin=None, afterPwin=None, top=[])
            try:
                if step.get("aiowError"):
                    raise ValueError(step["aiowError"])
                if step.get("aiow") is None:
                    raise ValueError("AIow 未返回本手的估值。")
                reply = aiow.validate_reply(step["aiow"], frame.n_actions)
                top = combat_diff.model_recommendations(
                    frame, decoder.schema, vocab, names, reply["actions"], reply["action"], step["action"])
                if (not all(isinstance(t, dict) and t.get("label") for t in top)
                        or not any(t.get("ai") is True for t in top)):
                    raise ValueError("AIow 的推荐无法对应到本手。")
                hand.update(pwin=reply["pwin"], top=top)
            except (ValueError, TypeError, RuntimeError, KeyError, IndexError, OverflowError) as exc:
                hand["estimateError"] = str(exc).strip() or "AIow 本手估值失败。"
            if steps and steps[-1]["pwin"] is not None:
                steps[-1]["afterPwin"] = hand["pwin"]
            steps.append(hand)
        if source[span.start]["phase"] != "action" and all(steps[i]["pwin"] is not None for i in span):
            steps[-1]["choiceBeforePwin"] = steps[span.start]["pwin"]
    return steps


def valid_cached(result, attempt):
    if result.get("engine") != "aiow" or result.get("attempt") != attempt:
        return False
    return valid_steps(result.get("playerSteps"))


def valid_steps(steps):
    if not isinstance(steps, list) or not steps:
        return False
    for i, hand in enumerate(steps):
        if (not isinstance(hand, dict) or hand.get("step") != i
                or type(hand.get("seq")) is not int or type(hand.get("turn")) is not int
                or type(hand.get("substep")) is not int or not isinstance(hand.get("top"), list)):
            return False
        if "estimateError" in hand:
            if (not isinstance(hand["estimateError"], str) or not hand["estimateError"].strip()
                    or "pwin" not in hand or hand["pwin"] is not None or hand["top"]
                    or hand.get("afterPwin") is not None or hand.get("choiceBeforePwin") is not None):
                return False
        elif (not aiow.valid_probability(hand.get("pwin"))
              or not any(isinstance(t, dict) and t.get("ai") is True for t in hand["top"])):
            return False
    return True
