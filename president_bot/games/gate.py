"""射龍門規則，不依賴 Discord。"""

from dataclasses import dataclass

from .casino import RANKS, SUITS, Card, rng

DECK = [(rank, suit) for rank in RANKS for suit in SUITS]


def point(card: Card) -> int:
    """A 為 1 點，J、Q、K 為 11、12、13 點。"""
    return RANKS.index(card[0]) + 1


@dataclass(frozen=True)
class Gate:
    low: Card
    high: Card
    shot: Card

    @property
    def pair(self) -> bool:
        return point(self.low) == point(self.high)

    @property
    def worst(self) -> int:
        """最多可能賠幾倍賭注，下注時先預扣。"""
        return 3 if self.pair else 2

    def result(self, direction: str = "") -> int:
        """回傳輸贏賭注的倍數。兩柱相同時 direction 為「上」或「下」。"""
        low, high, shot = point(self.low), point(self.high), point(self.shot)
        if shot in (low, high):
            return -self.worst  # 撞柱
        if self.pair:
            return 1 if (shot > low) == (direction == "上") else -1
        return 1 if low < shot < high else -1


def deal(cards: list[Card] | None = None) -> Gate:
    a, b, shot = cards or rng.sample(DECK, 3)
    low, high = sorted((a, b), key=point)
    return Gate(low, high, shot)
