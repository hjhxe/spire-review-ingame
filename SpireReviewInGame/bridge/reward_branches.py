"""Reconstruct the immediate result of a plain card reward from Advisor frames."""
import struct

import numpy as np
from spire import schema as s
from spire.proto import card_content_key, fnv1a32, frame_problems, parse_frame
from shop_branches import KNOWN_OWNED


def _card_vars(frame, row):
    offset, count = (int(row[c]) for c in (s.CardCol.VAR_OFF, s.CardCol.VAR_CNT))
    return frame.table(s.Table.VARS)[offset:offset + count] if count else frame.table(s.Table.VARS)[:0]


def _pack(frame, tables):
    head = bytearray(frame.payload[:s.DATA_OFFSET])
    data = bytearray()
    for table, rows in tables.items():
        raw = rows.astype("<i4", copy=False).tobytes()
        struct.pack_into("<iiiiI", head, s.DIR_OFFSET + table * s.DIR_STRIDE * 4,
                         table, len(rows), rows.shape[1], s.DATA_OFFSET + len(data), fnv1a32(raw))
        data.extend(raw)
    tail = max((int(row[3]) + int(row[1]) * int(row[2]) * 4 for row in frame.directory))
    for _ in range(int(frame.header[s.H.N_TABLES]) - s.N_TABLES):
        kind, rows, cols, off, checksum = struct.unpack_from("<iiiiI", frame.payload, tail)
        dest = s.DATA_OFFSET + len(data) + s.DIR_STRIDE * 4
        data.extend(struct.pack("<iiiiI", kind, rows, cols, dest, checksum))
        end = off + rows * cols * 4
        data.extend(frame.payload[off:end])
        tail = end
    struct.pack_into("<i", head, s.H.FRAME_BYTES * 4, len(head) + len(data))
    return bytes(head + data)


def _outcome(before, after, offer):
    tables = {table: after.table(table).copy() for table in s.Table}
    original = before.table(s.Table.CARDS)
    deck = {}
    for row in original[original[:, s.CardCol.ZONE] == s.Zone.DECK]:
        variables = _card_vars(before, row)
        deck[card_content_key(row, variables)] = (row.copy(), variables)
    if offer is not None:
        card = offer.copy()
        card[s.CardCol.ZONE] = s.Zone.DECK
        card[s.CardCol.POS] = -1
        variables = _card_vars(before, offer)
        key = card_content_key(card, variables)
        if key in deck:
            deck[key][0][s.CardCol.COUNT] += 1
        else:
            deck[key] = (card, variables)

    card_rows = []
    rebuilt_vars = []

    def add_vars(table, index, cols, row, variable_rows):
        off_col, count_col = cols
        row[off_col] = len(rebuilt_vars) if len(variable_rows) else -1
        row[count_col] = len(variable_rows)
        for variable in variable_rows:
            cell = variable.copy()
            cell[s.VarCol.OWNER_TABLE] = table
            cell[s.VarCol.OWNER_ROW] = index
            rebuilt_vars.append(cell)

    for key in sorted(deck):
        card, variables = deck[key]
        add_vars(s.Table.CARDS, len(card_rows), (s.CardCol.VAR_OFF, s.CardCol.VAR_CNT), card, variables)
        card_rows.append(card)
    old_vars = after.table(s.Table.VARS)
    for spec in s.SLICES:
        if spec.child != s.Table.VARS or spec.owner == s.Table.CARDS:
            continue
        for index, row in enumerate(tables[spec.owner]):
            offset, count = int(row[spec.off_col]), int(row[spec.cnt_col])
            add_vars(spec.owner, index, (spec.off_col, spec.cnt_col), row, old_vars[offset:offset + count])
    tables[s.Table.CARDS] = np.asarray(card_rows, dtype="<i4").reshape(-1, s.N_COLS[s.Table.CARDS])
    tables[s.Table.VARS] = np.asarray(rebuilt_vars, dtype="<i4").reshape(-1, s.N_COLS[s.Table.VARS])
    tables[s.Table.SEATS][0, s.SeatCol.DECK_COUNT] = sum(int(card[s.CardCol.COUNT]) for card in card_rows)
    return _pack(after, tables)


def reward_outcomes(before, after, chosen, vocab):
    if (before.kind != s.Kind.CARD_REWARD or after.kind != s.Kind.REWARD or
            before.episode_id != after.episode_id or before.step_id + 1 != after.step_id or
            before.gvals[s.G.TOTAL_FLOOR] != after.gvals[s.G.TOTAL_FLOOR] or
            before.gvals[s.G.CARD_REWARD_FLAGS] != s.CardRewardFlag.CAN_SKIP or
            before.gvals[s.G.N_SEATS] != 1 or before.gvals[s.G.IN_COMBAT] or after.gvals[s.G.IN_COMBAT] or
            after.rows[s.Table.REFS] or any(after.pub_rows[1:]) or after.sr_rows > 0):
        return {}
    allowed = KNOWN_OWNED - {"BOOK_OF_FIVE_RINGS"}
    if any(vocab.name("relic", int(row[s.RelicCol.RELIC_ID])) not in allowed
           for row in before.table(s.Table.RELICS)):
        return {}
    if (any(c[s.CardCol.ZONE] not in (s.Zone.DECK, s.Zone.OFFER) or c[s.CardCol.LINK_ROW] != -1
            for c in before.table(s.Table.CARDS)) or
            any(c[s.CardCol.ZONE] != s.Zone.DECK for c in after.table(s.Table.CARDS))):
        return {}
    seats_before = before.table(s.Table.SEATS).copy()
    seats_after = after.table(s.Table.SEATS).copy()
    seats_before[:, s.SeatCol.DECK_COUNT] = seats_after[:, s.SeatCol.DECK_COUNT]
    if not np.array_equal(seats_before, seats_after):
        return {}
    options = before.table(s.Table.OPTIONS)
    if (len(options) != 1 or options[0, s.OptionCol.KIND] != s.OptionKind.CARD_REWARD_ALT or
            vocab.name("card_reward_alt", int(options[0, s.OptionCol.KEY_ID])).upper() != "SKIP"):
        return {}
    cards = before.table(s.Table.CARDS)
    actions = {}
    for i, row in enumerate(before.table(s.Table.ACTIONS)):
        verb, table, index = (int(row[c]) for c in (s.ActionCol.VERB, s.ActionCol.SRC_TABLE, s.ActionCol.SRC_ROW))
        if (verb == s.Verb.PICK_OFFER_CARD and table == s.Table.CARDS and 0 <= index < len(cards)
                and cards[index, s.CardCol.ZONE] == s.Zone.OFFER):
            actions[i] = cards[index]
        elif verb == s.Verb.CHOOSE_OPTION and table == s.Table.OPTIONS and index == 0:
            actions[i] = None
        else:
            return {}
    if chosen not in actions or _outcome(before, after, actions[chosen]) != bytes(after.payload):
        return {}
    results = {i: _outcome(before, after, offer) for i, offer in actions.items()}
    if any(frame_problems(parse_frame(frame, verify_hashes=True)) for frame in results.values()):
        return {}
    return results
