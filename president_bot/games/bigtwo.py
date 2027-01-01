"""大老二規則（台灣常見玩法），不依賴 Discord。"""

from collections import Counter

from .casino import RANKS, SUITS, Card, rng

ORDER = ("3", "4", "5", "6", "7", "8", "9", "10", "J", "Q", "K", "A", "2")
SUIT_ORDER = "♣♦♥♠"
FOUR, STRAIGHT_FLUSH = "鐵支", "同花順"
HAND_SIZE = 13


def strength(card: Card) -> int:
    """單張大小，先比點數再比花色。"""
    return ORDER.index(card[0]) * 4 + SUIT_ORDER.index(card[1])


def _straight(cards: list[Card]) -> int | None:
    """順子的大小，不是順子則為 None。23456 最大，A2345 最小。"""
    numbers = sorted(RANKS.index(rank) + 1 for rank, _ in cards)
    if len(set(numbers)) != 5:
        return None
    by_rank = {card[0]: card for card in cards}
    if numbers == [2, 3, 4, 5, 6]:
        return 100 + SUIT_ORDER.index(by_rank["2"][1])
    if numbers == [1, 2, 3, 4, 5]:
        return -10 + SUIT_ORDER.index(by_rank["5"][1])
    if numbers == [1, 10, 11, 12, 13] or numbers[4] - numbers[0] == 4:
        return max(map(strength, cards))
    return None


def classify(cards: list[Card]) -> tuple[str, int] | None:
    """回傳 (牌型, 大小)，不是合法牌型則為 None。"""
    if len(cards) == 1:
        return "單張", strength(cards[0])
    if len(cards) == 2 and cards[0][0] == cards[1][0]:
        return "對子", max(map(strength, cards))
    if len(cards) != 5:
        return None
    straight = _straight(cards)
    if straight is not None:
        return (STRAIGHT_FLUSH if len({suit for _, suit in cards}) == 1 else "順子"), straight
    (rank, count), (_, second), *_ = Counter(rank for rank, _ in cards).most_common()
    if count == 4:
        return FOUR, ORDER.index(rank)
    if count == 3 and second == 2:
        return "葫蘆", ORDER.index(rank)
    return None


def beats(new: tuple[str, int], old: tuple[str, int]) -> bool:
    """同花順可壓過任何牌，鐵支可壓過同花順以外的牌，其他必須同牌型比大小。"""
    if new[0] == old[0]:
        return new[1] > old[1]
    power = {FOUR: 1, STRAIGHT_FLUSH: 2}
    return power.get(new[0], 0) > power.get(old[0], 0)


class BigTwo:
    def __init__(self, players: list[int], hands: list[list[Card]] | None = None):
        """hands 只供測試指定手牌。"""
        if hands is None:
            deck = [(rank, suit) for rank in RANKS for suit in SUITS]
            rng.shuffle(deck)
            hands = [deck[i * HAND_SIZE : (i + 1) * HAND_SIZE] for i in range(len(players))]
        self.players = players
        self.hands = {p: sorted(h, key=strength) for p, h in zip(players, hands)}
        # 持有最小牌的人先出，第一手必須包含它；四人時就是梅花 3
        self.opening: Card | None = min((c for h in hands for c in h), key=strength)
        self.turn = next(p for p, h in self.hands.items() if self.opening in h)
        self.table: list[Card] = []
        self.owner: int | None = None  # 桌上這手牌是誰出的
        self.passed: list[int] = []
        self.winner: int | None = None

    def _next(self) -> None:
        at = self.players.index(self.turn)
        self.turn = self.players[(at + 1) % len(self.players)]

    def play(self, cards: list[Card]) -> None:
        """由輪到的人出牌，不合法時丟出含原因的 ValueError。"""
        hand = self.hands[self.turn]
        if not cards or len(set(cards)) != len(cards) or any(c not in hand for c in cards):
            raise ValueError("請先選擇手上的牌。")
        kind = classify(cards)
        if kind is None:
            raise ValueError("不是合法的牌型。可出單張、對子、順子、葫蘆、鐵支、同花順。")
        if self.opening and self.opening not in cards:
            raise ValueError(f"第一手必須包含 {self.opening[1]}{self.opening[0]}。")
        if self.table and not beats(kind, classify(self.table)):
            raise ValueError("壓不過桌上的牌。")
        for card in cards:
            hand.remove(card)
        self.table, self.owner, self.opening, self.passed = sorted(cards, key=strength), self.turn, None, []
        if hand:
            self._next()
        else:
            self.winner = self.turn

    def skip(self) -> None:
        if not self.table:
            raise ValueError("輪到你先出牌，不能 Pass。")
        self.passed.append(self.turn)
        self._next()
        if self.turn == self.owner:  # 其他人都 Pass，由最後出牌的人重新開始
            self.table, self.passed = [], []

    def auto(self) -> None:
        """逾時：能 Pass 就 Pass，輪到先出則出最小的單張。"""
        if self.table:
            self.skip()
        else:
            self.play([self.hands[self.turn][0]])
