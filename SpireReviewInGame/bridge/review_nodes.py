"""Pair each displayed decision with the recorded result that belongs to it."""
from collections import Counter
from itertools import groupby
import re


CHOICE_CATEGORIES = {
    "CARDREWARD": "card", "BUNDLE": "card", "REST": "rest", "SHOP": "shop", "EVENT": "event",
}


def clean_choice(label):
    return re.sub(r"^选项\s*\d+\s*[:：]\s*", "", label.strip())


def comparable(before, after):
    return (before["session"] == after["session"] and before["model"] == after["model"]
            and before["pwin"] is not None and after["pwin"] is not None)


def ancient_choice_results(before, evaluated, actual_win):
    options = before.get("ancient_options") or before.get("top", [])
    results = [{**item, "win": actual_win} if item.get("played") and actual_win is not None else item
               for item in evaluated]
    for option in options:
        label = clean_choice(option["label"])
        if not label or any(
            label == item["label"] or item["label"].startswith(label + " · ")
            or (option.get("played") and item.get("played"))
            for item in results
        ):
            continue
        results.append({**option, "label": label, "win": actual_win if option.get("played") else None})
    return sorted(results, key=lambda item: (
        item.get("win") is not None, item.get("win") or 0, item.get("prob") or 0,
    ), reverse=True)


def _point(before, after, label, kind):
    category = kind
    if kind == "choice":
        category = CHOICE_CATEGORIES.get(before["kind"], "")
        if category == "event" and (before.get("ancient") or before.get("ancient_choice")):
            category = "ancient"
    result = dict(after)
    result.update(
        id=f"{before['id']}/result/{kind}", stage=label, review_kind=kind,
        review_category=category,
        replay_status=before.get("replay_status", ""),
        review_before=before["pwin"] if comparable(before, after) else None,
        review_label=label, review_source=before["id"],
        choice_results=(after["choice_results"] if after.get("choice_source") == before["id"] else []),
    )
    if kind == "fight" and before.get("reloaded"):
        result["reloaded"] = True
    if category == "ancient":
        result["choice_results"] = ancient_choice_results(before, result["choice_results"], result["pwin"])
    if category == "card" and not result["choice_results"]:
        result["choice_results"] = [
            dict(option, win=after["pwin"] if option["played"] and comparable(before, after) else None)
            for option in before.get("card_options", ())
        ]
    if kind == "choice" and before["kind"] not in {"CARDREWARD", "BUNDLE"}:
        result["effects"] = effects(before, after)
    played = next((option for option in result["choice_results"]
                   if option.get("played") and option.get("win") is not None), None)
    if played is not None:
        # The node's result must be the same estimate as the played option; a
        # transient display frame may otherwise leave the two inconsistent.
        result["pwin"] = played["win"]
        if after.get("model"):
            result["model"] = after["model"]
    return result


def effects(before, after):
    result = []
    for field, increase, decrease, unit in (
        ("hp", "回复", "失去", "点生命"),
        ("max_hp", "增加", "失去", "点最大生命"),
        ("gold", "获得", "花费或失去", "金币"),
    ):
        left, right = before.get(field), after.get(field)
        if left is not None and right is not None and left != right:
            result.append(f"{increase if right > left else decrease}{abs(right-left)} {unit}")
    for field, item in (("relic_state", "遗物"), ("potion_state", "药水")):
        if field not in before or field not in after:
            continue
        left, right = Counter(before[field]), Counter(after[field])
        for change, word in ((right - left, "获得"), (left - right, "失去或用掉")):
            result.extend(f"{word}{item}「{name}」" + (f" ×{count}" if count > 1 else "")
                          for name, count in change.items() if name)
    if "deck_state" not in before or "deck_state" not in after:
        return result
    def cards(frame):
        counts = Counter()
        for name, level, enchant, count in frame["deck_state"]:
            counts[name, level, enchant] += count
        return counts

    left, right = cards(before), cards(after)
    removed, added = left - right, right - left
    for (name, level, enchant), count in tuple(removed.items()):
        if not name:
            continue
        for new in tuple(added):
            if new[0] != name:
                continue
            matched = min(removed[(name, level, enchant)], added[new])
            if not matched:
                continue
            if new[1] > level and new[2] == enchant:
                label = f"升级「{name}」"
            elif new[1] == level and new[2] and new[2] != enchant:
                label = f"给「{name}」附魔「{new[2]}」"
            else:
                continue
            removed[(name, level, enchant)] -= matched
            added[new] -= matched
            result.append(label + (f" ×{matched}" if matched > 1 else ""))
    for change, word in ((removed, "移除"), (added, "加入")):
        result.extend(f"{word}「{name}{'+' * level}」" + (f" ×{count}" if count > 1 else "")
                      for (name, level, _), count in change.items() if count and name)
    return result


def _rest_label(row, floor):
    upgrades = [label for label, kind in floor.get("map_actions", []) if kind == "upgrade"]
    if row["chosen"].startswith(("锻造", "升级")):
        return "升级了" + "、".join(upgrades) if upgrades else "升级卡牌"
    if row["chosen"].startswith("休息"):
        return "睡觉"
    return clean_choice(row["chosen"])


def _finish_fight(before, after, complete, encounter, potions_used):
    label = "与" + encounter + "战斗" if encounter else "完成战斗"
    point = _point(before, after, label, "fight")
    estimate = before.get("predicted_hp")
    max_hp = before.get("max_hp")
    point["battle"] = {
        "floor": before["floor"], "id": before["id"], "start_hp": before["hp"],
        "before": before["pwin"], "predicted": round(estimate * max_hp, 1) if estimate is not None and max_hp else None,
        "actual": after["hp"] if complete else None, "actual_win": after["pwin"] if complete else None,
        "potions_used": potions_used,
    }
    if not complete:
        point["pwin"] = None
    return point


def _action_destination(floor, i, scored):
    start = floor[i]
    if start["id"] in scored:
        return scored[start["id"]]
    if i + 1 >= len(floor) or floor[i + 1]["session"] != start["session"]:
        return None
    allowed = {"CARDSELECT", "CONFIRM"}
    if start["kind"] == "EVENT":
        allowed |= {"REWARD", "CARDREWARD", "BUNDLE"}
    j = i + 1
    while j < len(floor) and floor[j]["session"] == start["session"] and floor[j]["kind"] in allowed:
        j += 1
    if j < len(floor) and floor[j]["session"] == start["session"]:
        return j
    return None


def _route_point(row):
    options = row["route_options"]
    picked = next(option for option in options if option["played"])
    point = _point(row, row, f"选择{picked['label']}", "route")
    point.update(pwin=picked.get("win"), choice_results=options)
    return point


def timeline(rows, history):
    points, battles = [], []
    records = {floor["floor"]: floor for floor in history}
    for number, group in groupby(rows, key=lambda row: row["floor"]):
        floor = list(group)
        record = records.get(number, {})
        scored = {row["choice_source"]: i for i, row in enumerate(floor)
                  if row.get("choice_source") and row.get("choice_results")}
        anchors = {}
        summaries = []
        routes = []
        purchases = []
        encounters = iter(record.get("encounters", []))
        last_shop = None

        def anchor(i, label):
            anchors.setdefault(i, {**floor[i], "stage": label})

        for i, row in enumerate(floor):
            if last_shop is not None and floor[last_shop]["session"] != row["session"]:
                last_shop = None
                purchases = []
            if row["kind"] == "SHOP":
                if last_shop is None:
                    anchor(i, "进入商店")
                last_shop = i
            if row["kind"] == "MAP":
                if last_shop is not None:
                    # Opening the map from the shop and returning leaves the visit
                    # open; only an actual travel decision ends it.
                    if row.get("decision_verb") != "TRAVEL" and not row.get("chosen"):
                        continue
                    before = floor[last_shop]
                    leave = _point(before, row, "离开商店", "shop")
                    leave.update(shop_purchases=purchases, gold_before=before.get("gold"), gold_after=row.get("gold"))
                    summaries.append((i, last_shop, leave))
                    last_shop = None
                    purchases = []
                anchor(i, "地图")
                if row.get("route_options"):
                    routes.append((i, len(floor), _route_point(row)))
            elif row["kind"] == "EVENT" and i == 0:
                anchor(i, "进入事件")

            if row["combat"]:
                last = floor[i - 1] if i else None
                if last and last["combat"] and (last["session"], last["won"]) == (row["session"], row["won"]):
                    continue
                end = i + 1
                while (end < len(floor) and floor[end]["combat"] and
                       (floor[end]["session"], floor[end]["won"]) == (row["session"], row["won"])):
                    end += 1
                complete = (end < len(floor) and not floor[end]["combat"] and floor[end]["session"] == row["session"]
                            and (floor[end]["won"] > row["won"] or floor[end]["hp"] == 0))
                index = end if complete else end - 1
                name = next(encounters, "")
                potions_used = [step["used_potion"] for step in floor[i:end] if step.get("used_potion")]
                result = _finish_fight(row, floor[index], complete, name, potions_used)
                anchor(i, "开战 · " + name if name else "开战")
                summaries.append((index, i, result))
                battles.append(result["battle"])
                continue

            chosen = row.get("chosen", "")
            if not chosen or row.get("reward_preview"):
                continue
            kind = row["kind"]
            verb = row.get("decision_verb", "")
            if kind == "CARDREWARD" or kind == "BUNDLE":
                label = clean_choice(chosen)
            elif kind == "REST" and (verb == "CHOOSE_OPTION" or not verb and not chosen.startswith("离开")):
                label = _rest_label(row, record)
            elif kind == "EVENT" and verb == "CHOOSE_OPTION" and clean_choice(chosen) not in {"继续", "离开"}:
                ancient = row.get("ancient_choice")
                label = "选择先古遗物" + ancient if ancient else clean_choice(chosen)
            elif kind == "SHOP" and verb == "CHOOSE_OPTION" and row.get("shop_purchase"):
                label = clean_choice(chosen)
            else:
                continue
            end = _action_destination(floor, i, scored)
            if end is None:
                continue
            after = floor[end]
            if kind == "SHOP":
                if after["kind"] != "SHOP":
                    continue
                if after.get("gold") == row.get("gold") and row["id"] not in scored:
                    continue
                if row.get("shop_removal"):
                    removed = next((clean_choice(step["chosen"]) for step in floor[i + 1:end]
                                    if step["chosen"].startswith("移除 ")), "")
                    label = removed or "移除卡牌"
                purchases.append(label)
            result = _point(row, after, label, "choice")
            if kind == "SHOP":
                result["gold_before"] = row.get("gold")
                result["gold_after"] = after.get("gold")
            summaries.append((end, i, result))

        # A summary represents its result on the curve. Keep other room/route anchors.
        occupied = {index for index, _, _ in summaries}
        ordered = summaries + routes + [(i, i, anchor_) for i, anchor_ in anchors.items() if i not in occupied]
        points.extend(point for _, _, point in sorted(ordered, key=lambda entry: (entry[0], entry[1])))
    return points, battles
