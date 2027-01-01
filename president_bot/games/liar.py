"""吹牛（大話骰）規則，不依賴 Discord。"""

from .casino import rng

DICE = 5


class LiarGame:
    def __init__(self, players: list[int]):
        self.dice = {p: DICE for p in players}
        self.order = list(players)
        self.turn = rng.choice(players)
        self.hands: dict[int, list[int]] = {}
        self.bid: tuple[int, int] | None = None  # (數量, 點數)
        self.bidder: int | None = None
        self.roll()

    def roll(self) -> None:
        self.hands = {p: sorted(rng.randint(1, 6) for _ in range(n)) for p, n in self.dice.items() if n}
        self.bid = self.bidder = None

    @property
    def alive(self) -> list[int]:
        return [p for p in self.order if self.dice[p]]

    @property
    def total(self) -> int:
        return sum(self.dice.values())

    @property
    def winner(self) -> int | None:
        return self.alive[0] if len(self.alive) == 1 else None

    def after(self, player: int) -> int:
        """順位在 player 之後、仍在場上的下一位。"""
        at = self.order.index(player)
        return next(p for p in self.order[at + 1 :] + self.order[: at + 1] if self.dice[p])

    def raise_to(self, count: int, face: int) -> str | None:
        """喊骰，不合法時回傳原因。"""
        if not 2 <= face <= 6:
            return "點數必須是 2 到 6，1 點是萬用，不能喊。"
        if not 1 <= count <= self.total:
            return f"數量必須是 1 到 {self.total}。"
        if self.bid and not (count > self.bid[0] or (count == self.bid[0] and face > self.bid[1])):
            return "必須增加數量，或數量不變但提高點數。"
        self.bid, self.bidder = (count, face), self.turn
        self.turn = self.after(self.turn)
        return None

    def actual(self) -> int:
        face = self.bid[1]
        return sum(die in (1, face) for hand in self.hands.values() for die in hand)

    def challenge(self) -> int:
        """由輪到的人抓上一位，回傳這一輪的輸家。"""
        return self.turn if self.actual() >= self.bid[0] else self.bidder

    def lose_die(self, loser: int) -> None:
        """輸家失去一顆骰子，由輸家先喊；若已淘汰則換下一位。"""
        self.dice[loser] -= 1
        self.turn = loser if self.dice[loser] else self.after(loser)
        self.roll()
