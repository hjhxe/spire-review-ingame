"""Estimate a chosen exit from the public map before entering its room."""

ROOM_LABELS = {
    "Unknown": "未知", "Shop": "商店", "Treasure": "宝箱", "RestSite": "火堆",
    "Monster": "普通怪", "Elite": "精英", "Boss": "首领", "Ancient": "远古之灵",
}


def route_choices(frame, picked, schema, vocab):
    if frame.gvals[schema.G.N_SEATS] != 1:
        return {}
    nodes = frame.table(schema.Table.MAP_NODES)
    exits = {}
    for index, action in enumerate(frame.table(schema.Table.ACTIONS)):
        target = int(action[schema.ActionCol.SRC_ROW])
        if (action[schema.ActionCol.VERB] == schema.Verb.TRAVEL
                and action[schema.ActionCol.SRC_TABLE] == schema.Table.MAP_NODES
                and 0 <= target < len(nodes)
                and nodes[target, schema.MapNodeCol.STATE] == schema.MapNodeState.REACHABLE):
            exits[index] = target
    if picked not in exits or len(set(exits.values())) != len(exits) or len(exits) < 2:
        return {}
    ordered = sorted(exits, key=lambda index: (nodes[exits[index], schema.MapNodeCol.COL],
                                               nodes[exits[index], schema.MapNodeCol.ROW]))
    directions = {2: ("左路", "右路"), 3: ("左路", "中路", "右路")}.get(len(exits))
    choices = {}
    for position, index in enumerate(ordered):
        target = exits[index]
        node = nodes[target]
        label = directions[position] if directions else f"从左第 {position + 1} 条路"
        if vocab is not None:
            try:
                kind = vocab.name("enum:MapPointType", int(node[schema.MapNodeCol.POINT_TYPE]))
            except (IndexError, KeyError, ValueError):
                kind = None
            if kind in ROOM_LABELS:
                label += f" · {ROOM_LABELS[kind]}"
        choices[index] = (target, label)
    return choices


def route_payloads(frame, choices):
    from branch_frames import collect_tables, pack, rows_with_vars, verified
    from spire import schema as s

    nodes = frame.table(s.Table.MAP_NODES)
    routes = frame.route
    targets = {target for target, _ in choices.values()}
    reachable = {i for i, node in enumerate(nodes) if node[s.MapNodeCol.STATE] == s.MapNodeState.REACHABLE}
    if targets != reachable or routes is None or set(routes[:, s.RouteCol.OWNER_ROW]) != targets:
        return

    actions = rows_with_vars(frame, s.Table.ACTIONS)
    for index, (target, _) in choices.items():
        map_rows = rows_with_vars(frame, s.Table.MAP_NODES)
        for other in targets - {target}:
            map_rows[other][0][s.MapNodeCol.STATE] = s.MapNodeState.NORMAL
        tables = collect_tables(frame, {s.Table.MAP_NODES: map_rows, s.Table.ACTIONS: [actions[index]]})
        trailers = {s.ROUTE_TABLE: routes[routes[:, s.RouteCol.OWNER_ROW] == target]}
        payload = pack(frame, tables, trailers=trailers)
        if not verified(payload):
            raise ValueError("The constrained route could not be represented as a valid map frame")
        yield index, payload
