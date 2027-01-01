"""21 點規則，不依賴 Discord。倍率單位與 casino.py 相同（百分之一倍，含本金）。"""

from .casino import SHOE, Card, rng

WIN, PUSH, LOSE, NATURAL = 200, 100, 0, 250
DEALER_STANDS = 17


def total(cards: list[Card]) -> int:
    """A 先算 11 點，爆牌時逐張改算 1 點。"""
    points = [11 if rank == "A" else 10 if rank in ("J", "Q", "K") else int(rank) for rank, _ in cards]
    value, aces = sum(points), points.count(11)
    while value > 21 and aces:
        value, aces = value - 10, aces - 1
    return value


def is_natural(cards: list[Card]) -> bool:
    return len(cards) == 2 and total(cards) == 21


class Blackjack:
    def __init__(self, deck: list[Card] | None = None):
        """deck 為發牌順序，只供測試指定牌局。"""
        self.deck = iter(deck if deck is not None else rng.sample(SHOE, 30))
        self.player: list[Card] = []
        self.dealer: list[Card] = []
        for _ in range(2):
            self.player.append(next(self.deck))
            self.dealer.append(next(self.deck))

    @property
    def dealt_natural(self) -> bool:
        """任一方開局就是 Blackjack，直接結束。"""
        return is_natural(self.player) or is_natural(self.dealer)

    def hit(self) -> int:
        self.player.append(next(self.deck))
        return total(self.player)

    def dealer_play(self) -> None:
        while total(self.dealer) < DEALER_STANDS:
            self.dealer.append(next(self.deck))

    def multiplier(self) -> int:
        mine, theirs = total(self.player), total(self.dealer)
        if mine > 21:
            return LOSE
        if is_natural(self.player) or is_natural(self.dealer):
            if is_natural(self.player) and is_natural(self.dealer):
                return PUSH
            return NATURAL if is_natural(self.player) else LOSE
        if theirs > 21 or mine > theirs:
            return WIN
        return PUSH if mine == theirs else LOSE
