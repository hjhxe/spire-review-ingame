"""Resolve recorded choices once, before either inference or timeline construction."""
from dataclasses import dataclass


@dataclass(frozen=True)
class ChoiceFlow:
    status: str
    end: int | None = None


def same_location(before, after, schema):
    return (before.episode_id == after.episode_id
            and before.gvals[schema.G.TOTAL_FLOOR] == after.gvals[schema.G.TOTAL_FLOOR]
            and before.gvals[schema.G.N_SEATS] == after.gvals[schema.G.N_SEATS] == 1)


def state_key(frame, schema):
    # Transport step IDs change on every visit; game state and relic evidence do not.
    return (frame.kind, frame.vocab_hash, bytes(frame.payload[schema.GLOBAL_OFFSET:]),
            getattr(frame, "relic_digest", None))


def verb(frame, action, schema):
    if 0 <= action < frame.n_actions:
        return frame.table(schema.Table.ACTIONS)[action, schema.ActionCol.VERB]
    return None


def cancelled_choices(records, schema):
    """Explicit back/cancel plus an exact return proves which unfinished steps were undone.

    Match the nearest visit, including submenu visits. Cancelling an inner menu
    must not undo its parent purchase or an earlier, already completed choice.
    """
    cancelled = set()
    visits = {}
    pending_cancel = None
    previous = None
    for i, (serial, kind, automatic, frame, actual, action) in enumerate(records):
        if (previous is not None and not same_location(previous, frame, schema)) or frame.gvals[schema.G.IN_COMBAT]:
            visits.clear()
            pending_cancel = None
        previous = frame
        if frame.gvals[schema.G.IN_COMBAT]:
            continue
        if automatic:
            continue
        key = state_key(frame, schema)
        if pending_cancel is not None:
            match = visits.get(key)
            if match is not None and match < pending_cancel:
                cancelled.update(record[0] for record in records[match:pending_cancel + 1])
                # Discard visits inside the abandoned branch, not visits before it.
                visits = {k: at for k, at in visits.items() if at < match}
            pending_cancel = None
        visits[key] = i
        if verb(frame, action, schema) == schema.Verb.CANCEL:
            pending_cancel = i
    return cancelled


def resolve_choices(records, schema, waits, previews=()):
    """Return completion/cancellation and the exact result serial for each opening action.

    `waits` owns the supported follow-up menu boundaries. Consumers must use this
    result rather than independently skipping menus or treating a return as success.
    """
    cancelled = cancelled_choices(records, schema) | set(previews)
    resolved = {}
    for i, (serial, kind, automatic, before, actual, action) in enumerate(records):
        if automatic or before.gvals[schema.G.IN_COMBAT] or not 0 <= action < before.n_actions:
            continue
        if not (kind in {"CARDREWARD", "BUNDLE"}
                or kind in {"REST", "SHOP", "EVENT"} and verb(before, action, schema) == schema.Verb.CHOOSE_OPTION):
            continue
        if serial in cancelled:
            resolved[serial] = ChoiceFlow("cancelled")
            continue
        resolved[serial] = ChoiceFlow("incomplete")
        for next_serial, _, _, following, _, _ in records[i + 1:]:
            if not same_location(before, following, schema):
                break
            if waits(before, action, following):
                continue
            resolved[serial] = ChoiceFlow("completed", next_serial)
            break
    return resolved
