"""Short-lived floor overview for the first read of a completed run."""
from time import monotonic

from decision_results import Results
import review
from run_journal import valid_hash


def _floor(row, record, names):
    rooms = record.get("rooms") or []
    stats = next(iter(record.get("player_stats") or []), {})
    kind = row["kind"]
    if kind == "未知房间" and rooms:
        kind = review.ROOM.get(rooms[0].get("room_type"), kind)
    events = [names.get("event", {}).get(room["model_id"][6:]) for room in rooms
              if (room.get("model_id") or "").startswith("EVENT.")]
    details = [name for name in events + row["encounters"] if name]
    stage = " · ".join([kind, *details])
    effects = []
    if row["hp"] is not None:
        maximum = f'/{row["max_hp"]}' if row["max_hp"] is not None else ""
        effects.append(f'血量  {row["hp"]}{maximum}')
    if row["gold"] is not None:
        effects.append(f'金币  {row["gold"]}')
    for field, label in (("damage", "受到伤害"), ("healed", "恢复血量")):
        if row[field]:
            effects.append(f"{label}  {row[field]}")

    def cards(items):
        result = []
        for card in items:
            key = card.get("id") if isinstance(card, dict) else card
            if isinstance(key, str) and key:
                name = review.model_title(names, "card", key.removeprefix("CARD."))
                if isinstance(card, dict) and card.get("current_upgrade_level"):
                    name += "+"
                result.append(name)
        return result

    picked = cards(c.get("card") for c in stats.get("card_choices") or [] if c.get("was_picked") is True)
    if picked:
        effects.append("选牌  " + "、".join(picked))
    for field, label in (("upgraded_cards", "升级"), ("cards_removed", "移除")):
        changed = cards(stats.get(field) or [])
        if changed:
            effects.append(label + "  " + "、".join(changed))
    return dict(id=f'floor/{row["floor"]}', floor=row["floor"], stage=stage, review_kind="floor",
                review_label="、".join(details) or kind, effects=effects, pwin=None)


class FloorPreview:
    """Display history immediately. Never use these points as decisions or replay inputs."""

    def __init__(self, run, path, history, names, emit):
        records = (entry for act in run["map_point_history"] for entry in act)
        self.points = {row["floor"]: _floor(row, record, names) for row, record in zip(history, records)}
        self.header = review.report_header(run, path)
        self.emit = emit
        self.changed = True
        self.flush()

    def flush(self):
        if self.changed:
            self.emit(dict(self.header, floor_preview=True, points=list(self.points.values())))
            self.changed = False
            self.last = monotonic()

    def observe(self, plan):
        # Choose the first non-peek observation on the retained path *before*
        # checking availability. A later draw cannot stand in for a missing one.
        first = {}
        for key, event in plan.frames.items():
            if not event.get("peek"):
                first.setdefault(event["floor"], key)
        replies = Results(plan.root)
        weights = None

        def accept(key, frame):
            nonlocal weights
            event = plan.frames[key]
            floor = event["floor"]
            if floor not in self.points or first.get(floor) != key or not plan.active(event):
                return
            entry = replies.recorded(*key, frame, False)
            if not entry or not valid_hash(entry.get("weights")):
                return
            result = entry["result"]
            model = result.get("model")
            if not isinstance(model, str) or not model or result.get("model_file") != model + ".pt":
                return
            identity = model, entry["weights"].upper()
            if weights is not None and identity != weights:
                return
            weights = identity
            self.points[floor] = dict(self.points[floor], pwin=result["pwin"], model=model,
                                      continuity=event["stream"])
            self.changed = True
            if monotonic() - self.last >= .45:
                self.flush()

        return accept
