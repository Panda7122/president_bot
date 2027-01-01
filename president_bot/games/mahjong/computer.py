"""電腦玩家：盡快聽牌，能胡就胡。"""

from .table import Action, Round
from .tiles import KINDS, counts, kind, shanten


def choose(game: Round, seat: int) -> Action:
    options = game.options[seat]
    if ("win",) in options:
        return ("win",)
    return claim(game, seat, options) if game.offered else turn(game, seat, options)


def need(game: Round, seat: int) -> int:
    return game.sets - len(game.melds[seat])


def best_discard(game: Round, seat: int, hand: list[int], allowed: list[int], missing: int) -> tuple[int, int]:
    """回傳 (打出的種類, 打出後的向聽數)，向聽數相同時選進張最多的。"""
    seen = counts(
        [kind(d.tile) for river in game.rivers for d in river] + [kind(t) for melds in game.melds for m in melds for t in m.tiles]
    )
    special = game.special and missing == game.sets
    after = {}
    for k in allowed:
        hand[k] -= 1
        after[k] = shanten(hand, missing, special)
        hand[k] += 1
    low = min(after.values())
    best, most = allowed[0], -1
    for k in (k for k in allowed if after[k] == low):
        hand[k] -= 1
        useful = 0
        for x in range(KINDS):
            left = 4 - hand[x] - seen[x]
            if left > 0:
                hand[x] += 1
                useful += left * (shanten(hand, missing, special) < low)
                hand[x] -= 1
        hand[k] += 1
        if useful > most:
            best, most = k, useful
    return best, low


def turn(game: Round, seat: int, options: list[Action]) -> Action:
    hand = counts(game.kinds(seat))
    riichi = [a[1] for a in options if a[0] == "riichi"]
    allowed = riichi or [a[1] for a in options if a[0] == "discard"]
    choice, low = best_discard(game, seat, hand, allowed, need(game, seat))
    if riichi:
        return ("riichi", choice)
    for action in options:
        if action[0] == "kan":
            trial = list(hand)
            trial[action[1]] = 0
            added = hand[action[1]] == 1
            if shanten(trial, need(game, seat) - (not added), False) <= low:
                return action
    return ("discard", choice)


def claim(game: Round, seat: int, options: list[Action]) -> Action:
    k = kind(game.offered[1])
    hand, missing = counts(game.kinds(seat)), need(game, seat)
    now = shanten(hand, missing, game.special and missing == game.sets)
    if game.special:
        # 日本麻將副露後會失去立直，所以只有確定有役時才叫牌
        values = {27 + game.round_wind, 27 + game.wind(seat), 31, 32, 33}
        if k not in values and not any(m.kind in values for m in game.melds[seat]):
            return ("pass",)
    best, low = ("pass",), now
    for action in options:
        if action[0] not in ("pon", "chi"):
            continue
        trial = list(hand)
        for x in [k, k] if action[0] == "pon" else [x for x in range(action[1], action[1] + 3) if x != k]:
            trial[x] -= 1
        allowed = sorted({x for x in range(KINDS) if trial[x]} - game.banned_after_call(seat, action, game.offered[1]))
        after = best_discard(game, seat, trial, allowed, missing - 1)[1]
        if after < low:
            best, low = action, after
    return best
