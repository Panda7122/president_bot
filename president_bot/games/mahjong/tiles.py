"""麻將牌的表示法與牌型計算，台灣與日本麻將共用。

每張牌是 0–143 的整數，除以 4 是種類：0–8 萬、9–17 筒、18–26 條、27–30 東南西北、31–33 白發中。
136–143 是花牌，各只有一張，種類為 34–41。
"""

from functools import lru_cache

NUMBERS = "一二三四五六七八九"
WINDS = "東南西北"
FLOWERS = "春夏秋冬梅蘭竹菊"
NAMES = tuple(
    [f"{n}{suit}" for suit in "萬筒條" for n in NUMBERS] + list(WINDS) + list("白發中") + list(FLOWERS)
)
KINDS = 34
TERMINALS = (0, 8, 9, 17, 18, 26, *range(27, 34))  # 么九牌

Groups = tuple[tuple[int, ...], ...]


def kind(tile: int) -> int:
    return tile // 4 if tile < 136 else 34 + tile - 136


def counts(kinds) -> list[int]:
    result = [0] * KINDS
    for k in kinds:
        result[k] += 1
    return result


@lru_cache(20_000)
def _melds(part: tuple[int, ...], runs: bool) -> tuple[Groups, ...]:
    """把一門花色全部拆成順子與刻子的所有方法，組合內的數字是該花色的第幾張。"""
    first = next((i for i, n in enumerate(part) if n), None)
    if first is None:
        return ((),)
    result = []
    if part[first] >= 3:
        rest = list(part)
        rest[first] -= 3
        result += [((first,) * 3, *more) for more in _melds(tuple(rest), runs)]
    if runs and first <= 6 and part[first + 1] and part[first + 2]:
        rest = list(part)
        for i in range(3):
            rest[first + i] -= 1
        result += [((first, first + 1, first + 2), *more) for more in _melds(tuple(rest), runs)]
    return tuple(result)


SUITS = ((0, 9), (9, 18), (18, 27), (27, 34))


def divisions(hand: list[int]) -> list[tuple[int, Groups]]:
    """手牌（不含副露）拆成一對加若干面子的所有方法，回傳 (對子, 面子)。拆不開則為空。"""
    sizes = [sum(hand[a:b]) % 3 for a, b in SUITS]
    if sorted(sizes) != [0, 0, 0, 2]:
        return []
    with_pair = sizes.index(2)
    others: list[Groups] = [()]
    for i, (a, b) in enumerate(SUITS):
        if i != with_pair:
            found = _melds(tuple(hand[a:b]), i < 3)
            others = [done + tuple(tuple(a + x for x in g) for g in new) for done in others for new in found]
    if not others:
        return []
    a, b = SUITS[with_pair]
    result = []
    for pair in range(a, b):
        if hand[pair] >= 2:
            part = hand[a:b]
            part[pair - a] -= 2
            for new in _melds(tuple(part), with_pair < 3):
                shifted = tuple(tuple(a + x for x in g) for g in new)
                result += [(pair, done + shifted) for done in others]
    return result


def is_seven_pairs(hand: list[int]) -> bool:
    return sum(hand) == 14 and hand.count(2) == 7


def is_thirteen_orphans(hand: list[int]) -> bool:
    return sum(hand) == 14 and all(hand[k] for k in TERMINALS) and sum(hand[k] for k in TERMINALS) == 14


def is_complete(hand: list[int], special: bool) -> bool:
    """special 代表也接受日本麻將的七對子與國士無雙。"""
    return bool(divisions(hand)) or special and (is_seven_pairs(hand) or is_thirteen_orphans(hand))


@lru_cache(4096)
def _waits(hand: tuple[int, ...], special: bool) -> tuple[int, ...]:
    result = []
    trial = list(hand)
    for k in range(KINDS):
        if trial[k] < 4:
            trial[k] += 1
            if is_complete(trial, special):
                result.append(k)
            trial[k] -= 1
    return tuple(result)


def waits(hand: list[int], special: bool) -> tuple[int, ...]:
    """還差一張的手牌在聽哪些牌。自己已經拿滿四張的不算。"""
    return _waits(tuple(hand), special)


@lru_cache(50_000)
def _blocks(part: tuple[int, ...], runs: bool) -> frozenset[tuple[int, int, int]]:
    """一門花色能組成的 (面子, 搭子, 對子) 數量，對子最多保留一個當作將眼。"""
    first = next((i for i, n in enumerate(part) if n), None)
    if first is None:
        return frozenset({(0, 0, 0)})

    def take(*used: int):
        rest = list(part)
        for i in used:
            rest[i] -= 1
        return _blocks(tuple(rest), runs)

    found = set(take(first))
    if part[first] >= 3:
        found |= {(m + 1, t, p) for m, t, p in take(first, first, first)}
    if part[first] >= 2:
        for m, t, p in take(first, first):
            found.add((m, t + 1, p))
            if not p:
                found.add((m, t, 1))
    if runs:
        for gap in (1, 2):
            if first + gap <= 8 and part[first + gap]:
                found |= {(m, t + 1, p) for m, t, p in take(first, first + gap)}
        if first <= 6 and part[first + 1] and part[first + 2]:
            found |= {(m + 1, t, p) for m, t, p in take(first, first + 1, first + 2)}
    # 只留下不會被其他組合完全勝過的
    return frozenset(x for x in found if not any(y != x and all(a >= b for a, b in zip(y, x)) for y in found))


def shanten(hand: list[int], need: int, special: bool) -> int:
    """距離聽牌還差幾張：0 是聽牌，-1 是已經胡牌。need 是還需要的面子數。"""
    totals = {(0, 0, 0)}
    for i, (a, b) in enumerate(SUITS):
        new = _blocks(tuple(hand[a:b]), i < 3)
        totals = {(m + x, t + y, max(p, z)) if not (p and z) else (m + x, t + y + 1, 1) for m, t, p in totals for x, y, z in new}
    best = min(2 * need - 2 * min(m, need) - min(t, need - min(m, need)) - p for m, t, p in totals)
    if special and sum(hand) >= 13:
        pairs, different = sum(n >= 2 for n in hand), sum(n > 0 for n in hand)
        best = min(best, 6 - pairs + max(0, 7 - different))
        orphans = [hand[k] for k in TERMINALS]
        best = min(best, 13 - sum(n > 0 for n in orphans) - any(n >= 2 for n in orphans))
    return best
