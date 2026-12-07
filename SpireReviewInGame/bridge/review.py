"""Local post-run review for Slay the Spire 2."""
from __future__ import annotations

import argparse
import bisect
import copy
import datetime as dt
import itertools
import json
import math
import os
import re
import struct
import subprocess
import sys
import threading
import traceback
import webbrowser
from collections import defaultdict
from functools import lru_cache
from pathlib import Path
from queue import Queue

HERE = Path(__file__).resolve().parent
LOCAL = Path(os.environ.get("LOCALAPPDATA", Path.home()))
ROAMING = Path(os.environ.get("APPDATA", Path.home()))
ADVISOR = LOCAL / "SpireAdvisor"
OUTPUT = LOCAL / "SpireReview"
RECORDED_MODEL = "Advisor 对局日志"
SETTINGS = {
    "log_decisions": True,
    "dump_frames": True,
    "start_visible": False,
    "show_topbar_winrate": False,
    "highlight_enabled": False,
    "assist_click_enabled": False,
    "autoplay_enabled": False,
    "auto_manage_server": True,
}
ROOM = {
    "monster": "普通战斗", "elite": "精英", "boss": "首领",
    "rest_site": "火堆", "rest": "火堆", "shop": "商店",
    "ancient": "远古之灵", "event": "事件", "unknown": "未知房间",
    "treasure": "宝箱", "treasure_room": "宝箱",
}
KINDS = {
    "COMBAT": "战斗", "CARDSELECT": "选卡", "CARDREWARD": "选牌奖励",
    "MAP": "路线", "SHOP": "商店", "REST": "火堆", "EVENT": "事件",
    "REWARD": "战斗奖励", "CONFIRM": "确认", "TREASURE": "宝箱",
    "BUNDLE": "牌组奖励", "CRYSTAL": "水晶",
}
CHARACTERS = {
    "IRONCLAD": "铁甲战士", "SILENT": "静默猎手", "DEFECT": "故障机器人",
    "REGENT": "储君", "NECROBINDER": "亡灵契约师", "FOOL": "愚者",
}
FRAME_FILE = re.compile(r"^(\d+)-(.+?)(-auto)?\.bin$")
SESSION = re.compile(r"^[0-9a-fA-F]{8}-\d+$")


def read_json(path):
    return json.loads(path.read_text(encoding="utf-8-sig"))


def write_json(path, data, *, compact=False):
    temporary = path.with_name(path.name + ".spire-review-tmp")
    temporary.write_text(json.dumps(data, ensure_ascii=False,
                                    indent=None if compact else 2,
                                    separators=(",", ":") if compact else None), encoding="utf-8")
    temporary.replace(path)


def asset_name(value):
    if isinstance(value, dict):
        value = value.get("id") or value.get("choice") or value.get("model_id")
    if value is None:
        return ""
    id_ = str(value).split(".")[-1]
    return id_.replace("_", " ").title() if id_.isupper() else id_


def char_key(value):
    return re.sub(r"[^A-Z0-9]", "", str(value or "").split(".")[-1].upper())


def kind_key(value):
    return re.sub(r"[^A-Z0-9]", "", str(value).upper())


def probability(value):
    if isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value):
        return min(1.0, max(0.0, float(value)))
    return None


def search_game():
    candidates = []
    configured = os.environ.get("SPIRE_REVIEW_GAME")
    if configured:
        candidates.append(Path(configured))
    try:
        import winreg

        for hive, key, name in (
            (winreg.HKEY_CURRENT_USER, r"Software\Valve\Steam", "SteamPath"),
            (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\WOW6432Node\Valve\Steam", "InstallPath"),
        ):
            try:
                with winreg.OpenKey(hive, key) as handle:
                    steam = Path(winreg.QueryValueEx(handle, name)[0])
            except OSError:
                continue
            libraries = [steam]
            list_path = steam / "steamapps" / "libraryfolders.vdf"
            if list_path.is_file():
                entries = re.findall(r'"path"\s+"([^"]+)"', list_path.read_text(encoding="utf-8", errors="replace"))
                libraries.extend(Path(item.replace("\\\\", "\\")) for item in entries)
            candidates.extend(lib / "steamapps/common/Slay the Spire 2" for lib in libraries)
    except ImportError:
        pass
    for game in dict.fromkeys(candidates):
        mod = game / "mods/SpireAdvisor"
        if (mod / "server/infer.py").is_file():
            return mod
    return None


def review_ready(mod):
    if mod is None:
        return False
    cfg = mod / "SpireAdvisor.config.json"
    try:
        settings = read_json(cfg)
        return settings.get("dump_frames") is True and settings.get("log_decisions") is True
    except (OSError, ValueError):
        return False


def edit_recording(restore=False):
    mod = search_game()
    if mod is None:
        raise RuntimeError("没有找到本地安装的 SpireAdvisor。")
    if os.name == "nt":
        processes = subprocess.run(
            ["tasklist.exe", "/FI", "IMAGENAME eq SlayTheSpire2.exe", "/NH"],
            capture_output=True, text=True, errors="replace", check=True,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        if re.search(r"(?im)^SlayTheSpire2\.exe\s", processes.stdout):
            raise RuntimeError("先彻底退出游戏，再运行这个文件。")
    cfg = mod / "SpireAdvisor.config.json"
    settings = read_json(cfg) if cfg.exists() else {}
    backup = OUTPUT / "advisor-settings-backup.json"
    OUTPUT.mkdir(parents=True, exist_ok=True)
    if restore:
        if not backup.exists():
            raise RuntimeError("没有找到要恢复的设置备份。")
        original = read_json(backup)
        for key in SETTINGS:
            if key in original:
                settings[key] = original[key]
            else:
                settings.pop(key, None)
        write_json(cfg, settings)
        backup.unlink()
        return "已恢复开启录制前的设置。已有的复盘记录仍可打开。"
    if not backup.exists():
        write_json(backup, {key: settings[key] for key in SETTINGS if key in settings})
    settings.update(SETTINGS)
    write_json(cfg, settings)
    if not review_ready(mod):
        raise RuntimeError("录制设置写入后校验失败。")
    return "录制已开启。以后直接开游戏，打完从「打开复盘」查看。"


def list_runs(limit=40):
    root = ROAMING / "SlayTheSpire2/steam"
    if not root.exists():
        return []
    files = []
    for path in root.rglob("*.run"):
        relative = path.relative_to(root)
        if relative.parts and relative.parts[0].isdigit():
            try:
                files.append((path.stat().st_mtime, path))
            except OSError:
                continue
    return [item[1] for item in sorted(files, key=lambda item: item[0], reverse=True)[:limit]]


def historic_floors(run, names=None):
    names = names or {}
    rows = []
    for act_index, act in enumerate(run.get("map_point_history") or [], 1):
        for entry in act:
            stats = next(iter(entry.get("player_stats") or []), {})
            room_types = entry.get("rooms") or []
            rkind = str(entry.get("map_point_type") or "")
            items = []
            for field, label in (
                ("event_choices", "事件"), ("rest_site_choices", "火堆"),
                ("bought_relics", "购买遗物"), ("bought_colorless", "购买无色牌"),
                ("upgraded_cards", "升级"), ("cards_removed", "移除"),
                ("potion_used", "用药"),
            ):
                values = [asset_name(item) or str(item) for item in (stats.get(field) or [])]
                if values:
                    items.append({"label": label, "text": "、".join(values)})
            cards = [
                {"name": asset_name(item.get("card")), "picked": bool(item.get("was_picked"))}
                for item in stats.get("card_choices") or []
            ]
            encounters = []
            for room in room_types:
                model = str(room.get("model_id") or "")
                if not model.startswith("ENCOUNTER."):
                    continue
                monsters = [model_title(names, "monster", str(item).split(".")[-1]) for item in room.get("monster_ids", [])]
                encounters.append(names.get("encounter", {}).get(model.split(".")[-1]) or "、".join(dict.fromkeys(monsters)))
            upgrades = [(model_title(names, "card", str(card).split(".")[-1]), "upgrade")
                        for card in stats.get("upgraded_cards", [])]
            rows.append(dict(
                floor=len(rows) + 1, act=act_index, kind=ROOM.get(rkind, rkind or "房间"),
                rooms=[asset_name(room.get("model_id")) for room in room_types if room.get("model_id")],
                hp=stats.get("current_hp"), max_hp=stats.get("max_hp"), gold=stats.get("current_gold"),
                damage=stats.get("damage_taken"), healed=stats.get("hp_healed"),
                choices=items, cards=cards, encounters=encounters, map_actions=upgrades,
            ))
    return rows


def find_sessions(run, path, frames_root):
    start = run.get("start_time")
    if not isinstance(start, (int, float)) or not frames_root.is_dir():
        return []
    end = path.stat().st_mtime
    if end < start:
        return []
    candidates = []
    for folder in frames_root.iterdir():
        if not folder.is_dir() or not SESSION.fullmatch(folder.name):
            continue
        files = frame_files(folder)
        if not files:
            continue
        first = files[0][0].stat().st_mtime
        last = files[-1][0].stat().st_mtime
        if start - 15 <= first <= end + 15 and start - 15 <= last <= end + 15:
            candidates.append((first, folder))
    return [folder for _, folder in sorted(candidates)]


def frame_files(folder):
    files = []
    for p in folder.glob("*.bin"):
        match = FRAME_FILE.fullmatch(p.name)
        if match:
            files.append((p, int(match[1]), kind_key(match[2]), bool(match[3])))
    return sorted(files, key=lambda item: item[1])


def picked_actions(root, sessions):
    rows = defaultdict(list)
    names = {folder.name for folder in sessions}
    for file in sorted(root.glob("decisions-*.jsonl")):
        with file.open(encoding="utf-8-sig", errors="replace") as stream:
            for line in stream:
                try:
                    item = json.loads(line)
                except ValueError:
                    continue
                if isinstance(item, dict) and item.get("game") in names:
                    rows[(item["game"], item.get("step"), kind_key(item.get("kind", "")))].append(item)
    return rows


class SpireNetBackend:
    def __init__(self, mod, models):
        if mod is None:
            raise RuntimeError("缺少已安装的 SpireAdvisor。")
        sys.path.insert(0, str(mod / "server"))
        from infer import AdvisorEngine
        from spire.proto import parse_frame
        from spire import schema
        import torch

        self.engine_type = AdvisorEngine
        self.parse = parse_frame
        self.schema = schema
        self.mod = mod
        self.models = models
        self.engine = None
        self.checkpoints = sorted(models.glob("*.pt"))
        if not self.checkpoints:
            raise RuntimeError("没有找到 SpireNet 的 .pt 权重。")
        torch.set_num_threads(min(4, max(1, (os.cpu_count() or 2) // 2)))

    def decode(self, data):
        return self.parse(data)

    def evaluate(self, frame, payload, session, serial, previous, automatic, expected):
        if self.engine is None:
            preferred = next((p for p in self.checkpoints if p.name.upper().startswith(expected + "-")), None)
            self.engine = self.engine_type(
                preferred or self.checkpoints[0], device="cpu", vocab_dir=self.mod / "vocab",
                models_dir=self.models, auto_switch_models=True,
            )
        result = self.engine.infer(
            req_id=serial, game=session, frame_bytes=payload, prev_action=previous, peek=automatic,
        )
        if not result.get("ok") or result.get("character_mismatch"):
            return {"notes": result.get("error") or "模型角色与局面不符"}
        return result

    def vocab(self):
        return self.engine.model.vocab if self.engine is not None else None


class JsonBackend:
    """Alternate AI exchange format. Records are keyed by Advisor session and frame serial."""
    def __init__(self, source, mod):
        if mod is None:
            raise RuntimeError("解码 Advisor 录制仍需本机的 SpireAdvisor。")
        sys.path.insert(0, str(mod / "server"))
        from spire.proto import parse_frame
        from spire import schema
        from spire.vocab import Vocab

        self.parse = parse_frame
        self.schema = schema
        self.vocab_obj = Vocab.load(mod / "vocab/vocab.json")
        self.records = {}
        data = read_json(source)
        for item in data.get("frames", []):
            self.records[(str(item["session"]), int(item["serial"]))] = item

    def decode(self, data):
        return self.parse(data)

    def evaluate(self, frame, payload, session, serial, previous, automatic, expected):
        return self.records.get((session, serial), {})

    def vocab(self):
        return self.vocab_obj


class RecordingBackend(JsonBackend):
    def __init__(self, mod):
        self.mod = mod
        sys.path.insert(0, str(mod / "server"))
        from spire import schema
        from spire.proto import parse_frame
        from spire.vocab import Vocab

        self.parse = parse_frame
        self.schema = schema
        self.vocab_obj = Vocab.load(mod / "vocab/vocab.json")
        self.records = {}


VERBS = {
    "PLAY_CARD": "打出", "END_TURN": "结束回合", "UNDO_END_TURN": "撤销结束回合",
    "USE_POTION": "喝下", "DISCARD_POTION": "弃置药水", "TRAVEL": "前往",
    "SELECT_CARD": "选择卡牌", "PICK_OFFER_CARD": "领取卡牌", "CONFIRM_SELECTION": "确认",
    "CHOOSE_OPTION": "选择选项", "SKIP": "跳过", "PROCEED": "继续",
    "OPEN_CHEST": "开宝箱", "CANCEL": "取消", "CRYSTAL_CLICK": "点击水晶",
}


def model_title(names, category, key):
    return names.get(category, {}).get(key) or asset_name(key)


def vocab_label(vocab, category, id_, names=None):
    if vocab is None or id_ < 2:
        return ""
    try:
        return model_title(names or {}, category, vocab.name(category, int(id_)))
    except (KeyError, IndexError):
        return ""


def potion_action_name(frame, action, schema, vocab, names):
    potions = frame.table(schema.Table.POTIONS)
    index = int(action[schema.ActionCol.SRC_ROW])
    if 0 <= index < len(potions):
        return vocab_label(vocab, "potion", potions[index][schema.PotionCol.POTION_ID], names)
    return ""


def card_action_name(frame, action, schema, vocab, names):
    if action[schema.ActionCol.SRC_TABLE] != schema.Table.CARDS:
        return ""
    index = int(action[schema.ActionCol.SRC_ROW])
    cards = frame.table(schema.Table.CARDS)
    if not 0 <= index < len(cards):
        return ""
    card = cards[index]
    name = vocab_label(vocab, "card", card[schema.CardCol.CARD_ID], names)
    return name + "+" * int(card[schema.CardCol.UPGRADE_LEVEL]) if name else ""


def room_inventory(frame, schema, vocab, names):
    return dict(
        deck_state=[
            [vocab_label(vocab, "card", card[schema.CardCol.CARD_ID], names),
             int(card[schema.CardCol.UPGRADE_LEVEL]),
             vocab_label(vocab, "enchantment", card[schema.CardCol.ENCHANT_ID], names),
             int(card[schema.CardCol.COUNT])]
            for card in frame.table(schema.Table.CARDS) if card[schema.CardCol.ZONE] == schema.Zone.DECK
        ],
        relic_state=[vocab_label(vocab, "relic", row[schema.RelicCol.RELIC_ID], names)
                     for row in frame.table(schema.Table.RELICS) if row[schema.RelicCol.ZONE] == schema.ItemZone.OWNED],
        potion_state=[vocab_label(vocab, "potion", row[schema.PotionCol.POTION_ID], names)
                      for row in frame.table(schema.Table.POTIONS) if row[schema.PotionCol.ZONE] == schema.ItemZone.OWNED],
    )


def choice_outcome(before, after, schema, vocab, names, cards=()):
    from review_nodes import effects

    seats = after.table(schema.Table.SEATS)
    if not len(seats) or vocab is None or "deck_state" not in before:
        return None
    seat = seats[0]
    state = room_inventory(after, schema, vocab, names)
    state.update(hp=int(seat[schema.SeatCol.HP]), max_hp=int(seat[schema.SeatCol.MAX_HP]),
                 gold=int(seat[schema.SeatCol.GOLD]))
    return dict(cards=list(cards), effects=effects(before, state))


def action_label(frame, idx, schema, vocab, names=None):
    actions = frame.table(schema.Table.ACTIONS)
    if idx < 0 or idx >= len(actions):
        return ""
    row = actions[idx]
    try:
        verb = schema.Verb(int(row[schema.ActionCol.VERB])).name
    except ValueError:
        return f"动作 #{idx + 1}"
    label = VERBS.get(verb, asset_name(verb))
    if verb in {"SELECT_CARD", "PICK_OFFER_CARD"}:
        name = card_action_name(frame, row, schema, vocab, names)
        if name:
            return f"{label} {name}"
    if verb == "PLAY_CARD":
        cards = frame.table(schema.Table.CARDS)
        card_row = int(row[schema.ActionCol.SRC_ROW])
        if 0 <= card_row < len(cards):
            card = cards[card_row]
            text = vocab_label(vocab, "card", card[schema.CardCol.CARD_ID], names)
            if text:
                label += " " + text + ("+" if card[schema.CardCol.UPGRADE_LEVEL] else "")
        creatures = frame.table(schema.Table.CREATURES)
        target = int(row[schema.ActionCol.TGT_ROW])
        if 0 <= target < len(creatures):
            name = vocab_label(vocab, "monster", creatures[target][schema.CreatureCol.MODEL_ID], names)
            if name:
                label += " → " + name
        return label
    if verb in {"USE_POTION", "DISCARD_POTION"}:
        name = potion_action_name(frame, row, schema, vocab, names)
        if name:
            return f"{label} {name}"
    return label if verb in {"END_TURN","UNDO_END_TURN","SKIP","PROCEED","CANCEL","CONFIRM_SELECTION","OPEN_CHEST"} else f"{label} #{idx + 1}"


@lru_cache(maxsize=2)
def game_choice_titles(game):
    paths = {f"localization/zhs/{category}s.json": category
             for category in ("card", "relic", "potion", "monster", "encounter", "event", "enchantment")}
    titles = {}
    try:
        with (game / "SlayTheSpire2.pck").open("rb") as stream:
            magic, format_, _, _, _, flags, base, directory = struct.unpack("<4sIIIIIQQ", stream.read(40))
            if (magic, format_, flags) != (b"GDPC", 3, 2):
                return titles
            stream.seek(directory)
            count, = struct.unpack("<I", stream.read(4))
            entries = []
            for _ in range(count):
                length, = struct.unpack("<I", stream.read(4))
                name = stream.read(length).rstrip(b"\0").decode("utf-8")
                offset, size, _, entry_flags = struct.unpack("<QQ16sI", stream.read(36))
                if name in paths and not entry_flags:
                    entries.append((paths[name], base + offset, size))
            for category, offset, size in entries:
                stream.seek(offset)
                data = json.loads(stream.read(size))
                titles[category] = {key.removesuffix(".title"): value for key, value in data.items()
                                    if key.endswith(".title")}
    except (OSError, ValueError, struct.error):
        pass
    return titles


@lru_cache(maxsize=2)
def official_label_pattern(game):
    data = {}
    for category in game_choice_titles(game).values():
        for asset, title in category.items():
            if "." not in asset:
                data[asset_name(asset).casefold()] = re.sub(r"\[/?[^\]]+\]", "", title)
    if not data:
        return None, data
    names = sorted(data, key=len, reverse=True)
    return re.compile(r"(?<![a-zA-Z])(?:" + "|".join(map(re.escape, names)) + r")(?![a-zA-Z])", re.I), data


def translate_label(game, label):
    if game is None or not label:
        return label
    pattern, titles = official_label_pattern(game)
    return pattern.sub(lambda match: titles[match.group(0).casefold()], label) if pattern else label


def card_reward_options(frame, schema):
    return [index for index, action in enumerate(frame.table(schema.Table.ACTIONS))
            if action[schema.ActionCol.VERB] in (schema.Verb.PICK_OFFER_CARD, schema.Verb.CHOOSE_OPTION, schema.Verb.SKIP)]


def branch_label(frame, index, schema, vocab, names):
    def title(category, id_):
        key = vocab.name(category, int(id_))
        return names.get(category, {}).get(key) or asset_name(key)

    if frame.kind == schema.Kind.CARD_REWARD:
        action = frame.table(schema.Table.ACTIONS)[index]
        if action[schema.ActionCol.VERB] == schema.Verb.SKIP:
            return "跳过卡牌奖励"
        if action[schema.ActionCol.VERB] == schema.Verb.CHOOSE_OPTION:
            option = frame.table(schema.Table.OPTIONS)[action[schema.ActionCol.SRC_ROW]]
            name = vocab_label(vocab, "card_reward_alt", option[schema.OptionCol.KEY_ID], names)
            return "跳过卡牌奖励" if name.upper() == "SKIP" else (name or action_label(frame, index, schema, vocab, names))
        name = card_action_name(frame, action, schema, vocab, names)
        return f"选牌 {name}" if name else action_label(frame, index, schema, vocab, names)
    if frame.kind == schema.Kind.SHOP:
        from shop_branches import ITEM_COLUMNS, shop_source

        if index == -1:
            return "暂不购买"
        _, option = shop_source(frame, index)
        table, row = map(int, option[[schema.OptionCol.REF_TABLE, schema.OptionCol.REF_ROW]])
        if table in ITEM_COLUMNS:
            _, _, _, column, category = ITEM_COLUMNS[table]
            item = frame.table(table)[row]
            label = title(category, item[column])
            if table == schema.Table.CARDS and item[schema.CardCol.UPGRADE_LEVEL]:
                label += "+"
            return f"购买 {label} ({int(option[schema.OptionCol.PRICE])}金)"
        return "移除卡牌"
    from event_branches import event_actions

    _, key = event_actions(frame, vocab)[index]
    if frame.gvals[schema.G.EVENT_FLAGS] & schema.EventFlag.ANCIENT:
        action = frame.table(schema.Table.ACTIONS)[index]
        option = frame.table(schema.Table.OPTIONS)[action[schema.ActionCol.SRC_ROW]]
        if option[schema.OptionCol.REF_TABLE] == schema.Table.RELICS:
            relic = frame.table(schema.Table.RELICS)[option[schema.OptionCol.REF_ROW]]
            return title("relic", relic[schema.RelicCol.RELIC_ID])
    option_title = names.get("event", {}).get(key)
    if option_title:
        return option_title
    key = key.split(".")[-1]
    events = {"NAB_THE_MAP": "顺走地图", "SLOWLY_FIND_AN_EXIT": "耐心寻找出口",
              "EXTRACT_CURRENT_PRIZE_1": "采集花蜜", "EXTRACT_CURRENT_PRIZE_2": "采集花蜜",
              "EXTRACT_INSTEAD": "采集花蜜", "POLLINOUS_CORE": "抵达核心",
              "REACH_DEEPER_1": "深入探索", "REACH_DEEPER_2": "深入探索"}
    return events.get(key, asset_name(key))


def branch_waits(before, picked, following, backend):
    from branch_frames import same_room
    from shop_branches import removal_purchase

    s = backend.schema
    if not same_room(before, following) or not 1 <= following.step_id - before.step_id <= 12:
        return False
    if before.kind == s.Kind.SHOP and following.kind in (s.Kind.CARD_SELECT, s.Kind.CONFIRM):
        return removal_purchase(before, picked, backend.vocab())
    if before.kind == s.Kind.EVENT and following.kind == s.Kind.REWARD:
        return backend.vocab().name("event", before.gvals[s.G.EVENT_ID]) == "THE_LEGENDS_WERE_TRUE"
    if before.kind in (s.Kind.EVENT, s.Kind.REST) and following.kind in (s.Kind.CARD_SELECT, s.Kind.CONFIRM):
        return True
    return False


def capture_branch_context(backend, session):
    from infer import _snapshot_cycle

    context = copy.copy(backend.engine.games[session])
    if context.history is not None:
        context.history = context.history.fork()
    context.cycle = _snapshot_cycle(context.cycle)
    return context


def iter_choice_scores(backend, pending, following, session, serial, expected, replay=None, folder=None, entries=(), logs=None):
    from event_branches import event_outcomes
    from review_nodes import clean_choice
    from reward_branches import reward_outcomes
    from shop_branches import shop_outcomes

    before, picked, labels, observed, context, menus = pending
    if replay is not None:
        try:
            native = yield from replay.choices(backend, pending, following, session, serial, expected, folder, entries, logs)
        except (OSError, ValueError, IndexError, KeyError, RuntimeError):
            observed["replay_status"] = replay.client.error or "房间重放未完成"
        else:
            if any(item["win"] is not None and not item["played"] for item in native):
                return native
    vocab = backend.vocab()
    s = backend.schema
    if before.kind == s.Kind.REST:
        options = {}
    elif before.kind == s.Kind.SHOP:
        options = shop_outcomes(before, following, picked, vocab, backend.engine.model.catalog)
    elif before.kind == s.Kind.CARD_REWARD:
        options = reward_outcomes(before, following, picked, vocab,
                                  getattr(getattr(backend.engine, "model", None), "catalog", None))
    else:
        options = event_outcomes(before, following, picked, vocab)
    choices = []
    names = game_choice_titles(backend.mod.parent.parent)
    key = f"{session}:choices:{serial}"
    backend.engine.games[key] = context
    try:
        for index, payload in options.items():
            frame = backend.decode(payload)
            result = backend.evaluate(frame, payload, key, serial, index, True, expected)
            score = probability(result.get("pwin"))
            if score is None or result.get("model") != observed["model"]:
                return []
            ancient = before.kind == s.Kind.EVENT and before.gvals[s.G.EVENT_FLAGS] & s.EventFlag.ANCIENT
            label = (None if ancient else labels.get(index)) or branch_label(before, index, s, vocab, names)
            if before.kind == s.Kind.EVENT:
                label = clean_choice(label)
            choice = dict(label=label, win=score, played=index == picked)
            outcome = choice_outcome(observed, frame, s, vocab, names)
            if outcome is not None:
                choice["outcomes"] = [outcome]
            choices.append(choice)
            yield
        from menu_branches import additional_scores

        yield from additional_scores(backend, before, following, picked, observed, menus, key, serial, expected, choices)
    finally:
        backend.engine.games.pop(key, None)
    if len(choices) < 2 or not any(choice.get("played") for choice in choices):
        return []
    if observed.get("replay_status"):
        observed["replay_status"] += "；备选由录制画面重建"
    return sorted(choices, key=lambda item: item["win"], reverse=True)


def iter_route_scores(backend, frame, choices, picked, row, context, expected):
    from route_branches import route_payloads

    key = f"{row['id']}:routes"
    backend.engine.games[key] = context
    estimates = []
    try:
        for index, payload in route_payloads(frame, choices):
            result = backend.evaluate(backend.decode(payload), payload, key, row["serial"], -1, True, expected)
            score = probability(result.get("pwin"))
            if score is None or result.get("model") != row["model"]:
                return []
            estimates.append(dict(label=choices[index][1], win=score, played=index == picked))
            yield
    finally:
        backend.engine.games.pop(key, None)
    return sorted(estimates, key=lambda item: item["win"], reverse=True)


def finish_scores(work):
    while True:
        try:
            next(work)
        except StopIteration as completion:
            return completion.value


def recorded_decisions(folder, entries, backend, logs, errors=None):
    used = defaultdict(int)
    for path, serial, kind, automatic in entries:
        try:
            frame = backend.decode(path.read_bytes())
        except (OSError, ValueError) as exc:
            if errors is not None and len(errors) < 3:
                errors.append(f"有画面无法读取（{type(exc).__name__}）。")
            continue
        key = (folder.name, int(frame.step_id), kind)
        matches = logs.get(key, ())
        actual = {}
        if not automatic and used[key] < len(matches):
            actual = matches[used[key]]
            used[key] += 1
        chosen = actual.get("chosen", -1)
        yield serial, kind, automatic, frame, actual, chosen if isinstance(chosen, int) else -1


def reward_return_visits(trace, schema):
    """Find card menus closed back to the identical reward list."""
    visits = set()
    for (_, before, _), (serial, frame, action), (_, after, _) in zip(trace, trace[1:], trace[2:]):
        if (frame.kind != schema.Kind.CARD_REWARD or before.kind != schema.Kind.REWARD
                or after.kind != schema.Kind.REWARD or not 0 <= action < frame.n_actions):
            continue
        verb = frame.table(schema.Table.ACTIONS)[action, schema.ActionCol.VERB]
        if (verb in (schema.Verb.SKIP, schema.Verb.CHOOSE_OPTION) and
                before.vocab_hash == after.vocab_hash and
                before.payload[schema.GLOBAL_OFFSET:] == after.payload[schema.GLOBAL_OFFSET:]):
            visits.add(serial)
    return visits


def offer_content(frame, schema):
    from spire.proto import card_content_key

    variables = frame.table(schema.Table.VARS)
    offered = []
    for card in frame.table(schema.Table.CARDS):
        if card[schema.CardCol.ZONE] == schema.Zone.OFFER:
            begin, count = (int(card[col]) for col in (schema.CardCol.VAR_OFF, schema.CardCol.VAR_CNT))
            offered.append(card_content_key(card, variables[begin:begin + count] if count > 0 else None))
    return tuple(offered)


def reward_previews(trace, schema):
    """Cancel earlier close actions once the player returns to the same offer."""
    returns = reward_return_visits(trace, schema)
    if not returns:
        return set()
    open_visits = defaultdict(list)
    previews = set()
    for index, (serial, frame, _) in enumerate(trace):
        if frame.kind not in (schema.Kind.REWARD, schema.Kind.CARD_REWARD, schema.Kind.MAP):
            open_visits.clear()
            continue
        if frame.kind != schema.Kind.CARD_REWARD or not index:
            continue
        _, reward, opened = trace[index - 1]
        if reward.kind != schema.Kind.REWARD:
            continue
        offer = offer_content(frame, schema)
        if not offer:
            continue
        key = int(frame.gvals[schema.G.TOTAL_FLOOR]), offer
        state = reward.payload[schema.GLOBAL_OFFSET:]
        still_open = []
        for earlier, earlier_reward, earlier_opened in open_visits[key]:
            if state == earlier_reward and earlier_opened >= 0 and opened >= 0 and earlier_opened != opened:
                # Identical-looking offers can belong to distinct reward entries.
                still_open.append((earlier, earlier_reward, earlier_opened))
            else:
                previews.add(earlier)
        if serial in returns:
            still_open.append((serial, state, opened))
        open_visits[key] = still_open
    return previews


def scan_frames(folder, entries, backend, logs, expected, errors, *, tracker=None, defer=False, replay=None):
    from route_branches import route_choices

    game_dir = backend.mod.parent.parent if getattr(backend, "mod", None) else None
    names = game_choice_titles(game_dir) if game_dir else {}
    tracker = tracker or folder.name
    if entries:
        schema = backend.schema
        records = list(recorded_decisions(folder, entries, backend, logs, errors))
        previews = reward_previews([(serial, frame, chosen) for serial, _, _, frame, _, chosen in records], schema)
        previous = -1
        pending_choice = None
        for serial, kind, automatic, frame, actual, chosen in records:
            payload = frame.payload
            seats = frame.table(schema.Table.SEATS)
            seat = seats[0] if len(seats) else None
            hp = int(seat[schema.SeatCol.HP]) if seat is not None else None
            health = int(seat[schema.SeatCol.MAX_HP]) if seat is not None else None
            game = frame.gvals
            choice_results = []
            choice_before = None
            choice_kind = ""
            choice_source = ""
            jobs = []
            if pending_choice is not None:
                try:
                    if not branch_waits(pending_choice[0], pending_choice[1], frame, backend):
                        choice_before = pending_choice[3]["pwin"]
                        choice_kind = pending_choice[3]["kind"]
                        choice_source = pending_choice[3]["id"]
                        work = iter_choice_scores(backend, pending_choice, frame, tracker, serial, expected,
                                                  replay, folder, entries, logs)
                        if defer:
                            jobs.append((choice_source, "choice_results", work))
                        else:
                            choice_results = finish_scores(work)
                        pending_choice = None
                    else:
                        pending_choice[5].append(frame)
                except (IndexError, KeyError, ValueError, RuntimeError) as exc:
                    pending_choice = None
                    if len(errors) < 3:
                        errors.append(f"有备选分支未完成估值（{type(exc).__name__}）。")
            try:
                result = backend.evaluate(frame, payload, tracker, serial, previous, automatic, expected)
            except Exception as exc:
                result = {}
                if len(errors) < 3:
                    errors.append(f"有画面未取得模型估值（{type(exc).__name__}: {exc}）。")
            if result.get("notes") and len(errors) < 3:
                errors.append(str(result["notes"]))
            pwin = probability(result.get("pwin"))
            model = result.get("model") or ("外部估值" if pwin is not None else "")
            if pwin is None:
                pwin = probability(actual.get("pwin"))
                if pwin is not None:
                    model = RECORDED_MODEL
            vocab = backend.vocab()
            prior_labels = {item["row"]: translate_label(game_dir, item.get("label"))
                            for item in actual.get("top3", []) if "row" in item}
            alternatives = [] if automatic else result.get("actions") or actual.get("top3", [])
            top = []
            for option in alternatives:
                index = option.get("row")
                if not isinstance(index, int) or index < 0 or option.get("banned"):
                    continue
                top.append(dict(
                    label=translate_label(game_dir, option.get("label")) or prior_labels.get(index) or action_label(frame, index, schema, vocab, names),
                    prob=probability(option.get("prob")), win=probability(option.get("win")), played=index == chosen,
                ))
                if len(top) == 3:
                    break
            context = {}
            if seat is not None:
                hand = frame.table(schema.Table.CARDS)
                context["energy"] = int(seat[schema.SeatCol.ENERGY])
                context["hand_count"] = int(seat[schema.SeatCol.HAND_COUNT])
                try:
                    hand_zone = int(schema.Zone.HAND)
                    context["hand"] = [
                        (vocab_label(vocab, "card", card[schema.CardCol.CARD_ID], names) or
                         f"卡牌 #{int(card[schema.CardCol.CARD_ID])}") +
                        ("+" if card[schema.CardCol.UPGRADE_LEVEL] else "")
                        for card in hand if int(card[schema.CardCol.ZONE]) == hand_zone
                    ]
                except AttributeError:
                    pass
            mark = {}
            if serial in previews:
                mark["reward_preview"] = True
            if kind == "EVENT" and game[schema.G.EVENT_FLAGS] & schema.EventFlag.ANCIENT:
                mark["ancient"] = True
            if not game[schema.G.IN_COMBAT] and kind != "COMBAT" and vocab is not None:
                mark.update(room_inventory(frame, schema, vocab, names))
            chosen_label = ""
            if 0 <= chosen < frame.n_actions:
                choice = frame.table(schema.Table.ACTIONS)[chosen]
                mark["decision_verb"] = schema.Verb(int(choice[schema.ActionCol.VERB])).name
                chosen_label = translate_label(game_dir, actual.get("chosen_label")) or action_label(frame, chosen, schema, vocab, names)
                if game[schema.G.IN_COMBAT] and mark["decision_verb"] == "USE_POTION":
                    mark["used_potion"] = potion_action_name(frame, choice, schema, vocab, names) or "药水"
                if kind == "SHOP":
                    from shop_branches import removal_purchase, shop_source

                    mark["shop_purchase"] = shop_source(frame, chosen) is not None
                    mark["shop_removal"] = mark["shop_purchase"] and removal_purchase(frame, chosen, vocab)
                if mark.get("ancient") and mark["decision_verb"] == "CHOOSE_OPTION":
                    src = int(choice[schema.ActionCol.SRC_ROW])
                    option = frame.table(schema.Table.OPTIONS)[src]
                    if option[schema.OptionCol.REF_TABLE] == schema.Table.RELICS:
                        relic = frame.table(schema.Table.RELICS)[option[schema.OptionCol.REF_ROW]]
                        mark["ancient_choice"] = vocab_label(vocab, "relic", relic[schema.RelicCol.RELIC_ID], names)
            row = dict(
                serial=serial, id=f"{folder.name}:{serial}", session=folder.name, step=int(frame.step_id),
                kind=kind, act=int(game[schema.G.ACT_INDEX]) + 1, floor=int(game[schema.G.TOTAL_FLOOR]),
                won=int(game[schema.G.COMBATS_WON]), combat=bool(game[schema.G.IN_COMBAT]),
                round=int(game[schema.G.COMBAT_ROUND]), automatic=automatic,
                hp=hp, max_hp=health, predicted_hp=probability(result.get("hp_pred")), pwin=pwin, model=model,
                chosen=chosen_label, gold=int(seat[schema.SeatCol.GOLD]) if seat is not None else None,
                top=top, context=context, choice_results=choice_results, choice_before=choice_before,
                choice_kind=choice_kind, choice_source=choice_source, **mark,
            )
            if mark.get("ancient") and not automatic and vocab is not None and mark.get("decision_verb") == "CHOOSE_OPTION":
                from event_branches import event_actions
                from review_nodes import clean_choice

                weights = {option.get("row"): probability(option.get("prob"))
                           for option in alternatives if not option.get("banned")}
                row["ancient_options"] = [
                    dict(label=clean_choice(prior_labels.get(index) or branch_label(frame, index, schema, vocab, names)),
                         prob=weights.get(index), played=index == chosen)
                    for index in event_actions(frame, vocab)
                ]
            if kind == "CARDREWARD" and not automatic and vocab is not None:
                row["card_options"] = [
                    dict(label=branch_label(frame, index, schema, vocab, names), played=index == chosen)
                    for index in card_reward_options(frame, schema)
                ]
            if kind == "MAP" and not automatic:
                choices = route_choices(frame, chosen, schema, vocab or getattr(backend, "vocab_obj", None))
                if choices:
                    row["route_options"] = [dict(label=label, played=index == chosen)
                                            for index, (_, label) in choices.items()]
                    if isinstance(backend, SpireNetBackend) and pwin is not None and result.get("model") == model:
                        context = capture_branch_context(backend, tracker)
                        work = iter_route_scores(backend, frame, choices, chosen, row, context, expected)
                        if defer:
                            jobs.append((row["id"], "route_options", work))
                        else:
                            try:
                                estimates = finish_scores(work)
                                if estimates:
                                    row["route_options"] = estimates
                            except (IndexError, KeyError, ValueError, RuntimeError) as exc:
                                if len(errors) < 3:
                                    errors.append(f"有路线未完成估值（{type(exc).__name__}）。")
            if (pending_choice is None and serial not in previews and isinstance(backend, SpireNetBackend) and pwin is not None and
                    kind in ("CARDREWARD", "SHOP", "EVENT", "REST") and 0 <= chosen < frame.n_actions and not automatic):
                action = frame.table(schema.Table.ACTIONS)[chosen, schema.ActionCol.VERB]
                if kind == "CARDREWARD" or action == schema.Verb.CHOOSE_OPTION:
                    labels = {**prior_labels, chosen: row["chosen"]}
                    pending_choice = (frame, chosen, labels, row, capture_branch_context(backend, tracker), [])
            if not automatic:
                previous = chosen
            yield row, jobs


def process_frames(sessions, backend, advisor, expected, progress):
    logs = picked_actions(advisor, sessions)
    rows = []
    errors = []
    groups = {folder: frame_files(folder) for folder in sessions}
    total = sum(map(len, groups.values()))
    for folder, entries in groups.items():
        for row, _ in scan_frames(folder, entries, backend, logs, expected, errors):
            rows.append(row)
            if len(rows) == 1 or len(rows) % 15 == 0 or len(rows) == total:
                progress(f"正在分析 {len(rows)} / {total} 个决策画面…")
    return rows, errors


def review_path(rows):
    """Keep the last attempt when a new recording starts the same fight over."""
    retained = []
    restarted = []
    for session, group in itertools.groupby(rows, key=lambda row: row["session"]):
        attempt = list(group)
        first = attempt[0]
        continuity = session
        if retained:
            previous = retained[-1]
            fight = (first["act"], first["floor"], first["won"])
            if (previous["combat"] and first["combat"] and first["round"] == 1 and
                    fight == (previous["act"], previous["floor"], previous["won"])):
                continuity = previous["continuity"]
                while retained:
                    row = retained[-1]
                    if not row["combat"] or (row["act"], row["floor"], row["won"]) != fight:
                        break
                    retained.pop()
                restarted.append(first["floor"])
                first["reloaded"] = True
        for row in attempt:
            row["continuity"] = continuity
        retained.extend(attempt)
    for row, following in zip(retained, retained[1:]):
        if row["chosen"] and row["session"] == following["session"]:
            row["action_after_hp"] = following["hp"]
            if row["model"] == following["model"]:
                row["action_after_pwin"] = following["pwin"]
    return retained, restarted


def drops(rows, combat_only=False):
    result = []
    for left, right in zip(rows, rows[1:]):
        if left["continuity"] != right["continuity"] or left["model"] != right["model"]:
            continue
        if combat_only and (not left["combat"] or not left["chosen"] or left["session"] != right["session"]):
            continue
        if combat_only and (left["floor"] != right["floor"] or left["won"] != right["won"] and right["combat"]):
            continue
        if left["pwin"] is None or right["pwin"] is None:
            continue
        distance = left["pwin"] - right["pwin"]
        if distance > 0:
            result.append(dict(
                id=left["id"], after=right["id"], floor=left["floor"], round=left["round"],
                label=left.get("stage") or left.get("chosen") or "动作未匹配",
                after_label=right.get("stage"), before=left["pwin"], value=right["pwin"], loss=distance,
            ))
    return sorted(result, key=lambda item: item["loss"], reverse=True)


def build_report(run_path, *, advisor=ADVISOR, mod=None, sessions_override=None, external=None, progress=print):
    run = read_json(run_path)
    history = historic_floors(run, game_choice_titles(mod.parent.parent) if mod else None)
    player = next(iter(run.get("players") or []), {})
    name = char_key(player.get("character"))
    sessions = sessions_override if sessions_override is not None else find_sessions(run, run_path, advisor / "frames")
    warnings = []
    rows = []
    if sessions:
        try:
            backend = JsonBackend(external, mod) if external else SpireNetBackend(mod, advisor / "models")
            rows, warnings = process_frames(sessions, backend, advisor, name, progress)
        except Exception as exc:
            if external:
                raise
            warnings.append(f"录制存在，无法启动分析后端（{type(exc).__name__}: {exc}）。")
    else:
        warnings.append("这局没有匹配的决策录制。")
    return assemble_report(run, run_path, history, sessions, rows, warnings)


def assemble_report(run, run_path, history, sessions, rows, warnings):
    from review_nodes import timeline as review_timeline

    warnings = list(warnings)
    rows = [dict(row) for row in rows]
    player = next(iter(run.get("players") or []), {})
    name = char_key(player.get("character"))
    if rows and rows[0]["floor"] > 1:
        warnings.append(f"最早可用的录制在第 {rows[0]['floor']} 层。")
    rows, restarted = review_path(rows)
    points, battles = review_timeline(rows, history)
    for row in (*points, *rows):
        for internal in ("deck_state", "relic_state", "potion_state", "used_potion"):
            row.pop(internal, None)
    if restarted:
        floors = "、".join(map(str, dict.fromkeys(restarted)))
        warnings.insert(0, f"第 {floors} 层战斗读档重打，已按最后一次计入。")
    when = run.get("start_time")
    stamp = dt.datetime.fromtimestamp(when).strftime("%Y-%m-%d %H:%M") if isinstance(when, (int, float)) else run_path.stem
    return dict(
        title=f"{CHARACTERS.get(name, asset_name(player.get('character')) or '对局')} · A{run.get('ascension', '—')}",
        result="弃局" if run.get("was_abandoned") else "通关" if run.get("win") else "未通关",
        date=stamp, version=run.get("build_id") or "", points=points,
        history=history, decisions=rows, battles=battles, warnings=warnings,
        model=sorted({row["model"] for row in rows if row["model"]}),
        sessions=[folder.name for folder in sessions],
        run_drops=drops(points), combat_drops=drops(rows, combat_only=True),
    )


def export_report(data, output):
    output.parent.mkdir(parents=True, exist_ok=True)
    payload = json.dumps(data, ensure_ascii=False, separators=(",", ":")).replace("<", "\\u003c")
    page = (HERE / "report.html").read_text(encoding="utf-8").replace("__SPIRE_REVIEW_DATA__", payload)
    output.write_text(page, encoding="utf-8")


def launch():
    import tkinter as tk
    from tkinter import filedialog, messagebox, ttk

    window = tk.Tk()
    window.title("尖塔复盘")
    window.geometry("660x355")
    window.minsize(585, 325)
    family = ("Microsoft YaHei UI", 11)
    window.option_add("*Font", family)
    body = ttk.Frame(window, padding=22)
    body.pack(fill="both", expand=True)
    ttk.Label(body, text="尖塔复盘", font=("Microsoft YaHei UI", 21, "bold")).pack(anchor="w")
    mod = search_game()
    ready = review_ready(mod)
    ttk.Label(
        body, wraplength=570, foreground="#16634b" if ready else "#925619",
        text="已开启静默录制。可以直接启动游戏。" if ready else "尚未开启录制。可以先看旧局摘要。录制请运行「首次开启记录.cmd」。",
    ).pack(anchor="w", pady=(7, 16))
    runs = list_runs()
    labels = []
    for path in runs:
        try:
            item = read_json(path)
            ch = char_key((item.get("players") or [{}])[0].get("character"))
            time = dt.datetime.fromtimestamp(path.stat().st_mtime).strftime("%m-%d %H:%M")
            labels.append(f"{time}  {CHARACTERS.get(ch, ch or '未知角色')}  A{item.get('ascension','—')}  ·  {'通关' if item.get('win') else '未通关'}  ·  {path.stem}")
        except (OSError, ValueError):
            labels.append(path.name)
    selector = ttk.Combobox(body, state="readonly", values=labels)
    selector.pack(fill="x", pady=(0, 10))
    if labels:
        selector.current(0)
    status = tk.StringVar(value="选择已结束的对局后生成复盘。生成的报告会在浏览器中打开。" if runs else "可用「选择 .run 文件」打开已有对局。")
    buttons = ttk.Frame(body)
    buttons.pack(fill="x")
    bus = Queue()
    pending = False

    def report(path):
        nonlocal pending
        if pending:
            return
        pending = True
        open_latest.config(state="disabled")
        browse.config(state="disabled")
        status.set("正在读取对局…")

        def process():
            try:
                data = build_report(path, mod=mod, progress=lambda message: bus.put(("status", message)))
                output = OUTPUT / "reports" / (re.sub(r"[^a-zA-Z0-9_.-]", "_", path.stem) + ".html")
                export_report(data, output)
                bus.put(("result", output))
            except Exception:
                bus.put(("error", traceback.format_exc(limit=4)))
        threading.Thread(target=process, daemon=True).start()

    def check():
        nonlocal pending
        while not bus.empty():
            kind, item = bus.get()
            if kind == "status":
                status.set(item)
                continue
            pending = False
            open_latest.config(state="normal" if runs else "disabled")
            browse.config(state="normal")
            if kind == "result":
                status.set(f"已生成复盘。\n{item}")
                webbrowser.open(item.as_uri())
            else:
                status.set("生成复盘失败。")
                messagebox.showerror("生成复盘失败", item)
        window.after(140, check)

    def browse_run():
        filename = filedialog.askopenfilename(filetypes=[("杀戮尖塔 2 历史", "*.run"), ("所有文件", "*.*")])
        if filename:
            report(Path(filename))

    open_latest = ttk.Button(buttons, text="生成复盘", command=lambda: report(runs[selector.current()]), state="normal" if runs else "disabled")
    open_latest.pack(side="left")
    browse = ttk.Button(buttons, text="选择 .run 文件", command=browse_run)
    browse.pack(side="left", padx=8)
    ttk.Label(body, textvariable=status, wraplength=570, justify="left").pack(anchor="w", pady=16)
    window.after(140, check)
    window.mainloop()


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--setup", action="store_true")
    parser.add_argument("--restore", action="store_true")
    parser.add_argument("--run", type=Path)
    parser.add_argument("--session", type=Path, action="append")
    parser.add_argument("--advisor", type=Path, default=ADVISOR)
    parser.add_argument("--output", type=Path)
    parser.add_argument("--backend-output", type=Path)
    args = parser.parse_args()
    if args.setup or args.restore:
        import tkinter as tk
        from tkinter import messagebox
        root = tk.Tk()
        root.withdraw()
        try:
            messagebox.showinfo("尖塔复盘", edit_recording(args.restore))
        except Exception as exc:
            messagebox.showerror("尖塔复盘", str(exc))
            return 1
        finally:
            root.destroy()
    elif args.run:
        data = build_report(args.run, advisor=args.advisor, mod=search_game(), sessions_override=args.session, external=args.backend_output)
        output = (args.output or OUTPUT / "reports" / f"{args.run.stem}.html").resolve()
        export_report(data, output)
        print(str(output))
    else:
        launch()
    return 0


if __name__ == "__main__":
    sys.exit(main())
