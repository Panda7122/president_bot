"""賭場遊戲規則，不依賴 Discord。

倍率一律以「百分之一倍」的整數表示並包含本金，例如 250 代表 2.50 倍，
避免浮點誤差造成派彩少 1 元。
"""

import math
from dataclasses import dataclass, field
from random import SystemRandom

rng = SystemRandom()

RETURN_RATE = 97  # 火箭、地雷、電梯的期望返還率（%）
MAX_MULTIPLIER = 100_000  # 單局最高 1000 倍


def payout(bet: int, multiplier: int) -> int:
    return bet * multiplier // 100


def fmt(multiplier: int) -> str:
    return f"{multiplier // 100}.{multiplier % 100:02d} 倍"


# ---------- 擲硬幣 ----------
def flip_coin() -> str:
    return rng.choice(("正面", "反面"))


# ---------- 拉霸 ----------
# 3×3，由左到右、由上到下編號 0 到 8
# 圖案: (權重, 一條連線的倍率)
SLOT_SYMBOLS = {
    "🍒": (30, 150),
    "🍋": (25, 200),
    "🍊": (20, 300),
    "🔔": (13, 600),
    "⭐": (8, 1_500),
    "💎": (4, 5_000),
}
SLOT_LINES = ((0, 1, 2), (3, 4, 5), (6, 7, 8), (0, 3, 6), (1, 4, 7), (2, 5, 8), (0, 4, 8), (2, 4, 6))


def spin_slots() -> list[str]:
    return rng.choices(list(SLOT_SYMBOLS), [w for w, _ in SLOT_SYMBOLS.values()], k=9)


def slots_wins(grid: list[str]) -> list[str]:
    """每條連線的圖案，沒有連線則為空。"""
    return [grid[a] for a, b, c in SLOT_LINES if grid[a] == grid[b] == grid[c]]


def slots_multiplier(grid: list[str]) -> int:
    """所有連線的倍率相加。"""
    return sum(SLOT_SYMBOLS[symbol][1] for symbol in slots_wins(grid))


# ---------- 彈珠台 ----------
PLINKO_BINS = [3_000, 800, 300, 150, 100, 75, 50, 75, 100, 150, 300, 800, 3_000]


def drop_ball() -> list[int]:
    """回傳每根釘子的方向，0 為左、1 為右；總和即為落入的格子。"""
    return [rng.randrange(2) for _ in range(len(PLINKO_BINS) - 1)]


# ---------- 幸運轉盤 ----------
# (倍率, 區塊大小)
WHEEL = [(0, 40), (50, 24), (150, 20), (200, 11), (500, 4), (1_000, 1)]


def spin_wheel() -> int:
    return rng.choices([m for m, _ in WHEEL], [w for _, w in WHEEL])[0]


# ---------- 採地雷 ----------
MINES_CELLS = 20


@dataclass
class Mines:
    mine_count: int
    mines: frozenset[int] = frozenset()
    opened: set[int] = field(default_factory=set)
    exploded: int | None = None

    def __post_init__(self):
        if not 1 <= self.mine_count < MINES_CELLS:
            raise ValueError("地雷數量不正確")
        if not self.mines:
            self.mines = frozenset(rng.sample(range(MINES_CELLS), self.mine_count))

    @property
    def multiplier(self) -> int:
        return self.multiplier_at(len(self.opened))

    def multiplier_at(self, k: int) -> int:
        """翻開 k 個安全格時的倍率。"""
        if k == 0:
            return 100
        fair = RETURN_RATE * math.comb(MINES_CELLS, k) // math.comb(MINES_CELLS - self.mine_count, k)
        return min(fair, MAX_MULTIPLIER)

    @property
    def completed(self) -> bool:
        return (
            len(self.opened) == MINES_CELLS - self.mine_count
            or self.multiplier >= MAX_MULTIPLIER
        )

    def open(self, cell: int) -> bool:
        """翻開一格，安全則回傳 True。"""
        if cell in self.mines:
            self.exploded = cell
            return False
        self.opened.add(cell)
        return True


# ---------- 電梯 ----------
# 從第 n 層往上一層的成功率（%），第一項為 1 樓到 2 樓
ELEVATOR_CHANCES = [95, 90, 85, 80, 75, 70, 65, 60, 55]
ELEVATOR_TOP = len(ELEVATOR_CHANCES) + 1


def elevator_multiplier(floor: int) -> int:
    if floor == 1:
        return 100
    steps = ELEVATOR_CHANCES[: floor - 1]
    return RETURN_RATE * 100 ** len(steps) // math.prod(steps)


def ride_elevator(floor: int) -> bool:
    return rng.randrange(100) < ELEVATOR_CHANCES[floor - 1]


# ---------- 火箭飛天 ----------
ROCKET_GROWTH = 0.08  # 約 8.7 秒到 2 倍


def rocket_crash_point() -> int:
    return min(max(100, int(RETURN_RATE / (1 - rng.random()))), MAX_MULTIPLIER)


def rocket_multiplier(seconds: float) -> int:
    return int(100 * math.exp(ROCKET_GROWTH * max(0.0, seconds)))


def rocket_flight_time(multiplier: int) -> float:
    return math.log(multiplier / 100) / ROCKET_GROWTH


# ---------- 百家樂 ----------
RANKS = ("A", "2", "3", "4", "5", "6", "7", "8", "9", "10", "J", "Q", "K")
SUITS = ("♠", "♥", "♦", "♣")
SHOE = [(rank, suit) for rank in RANKS for suit in SUITS] * 8
Card = tuple[str, str]


def card_value(card: Card) -> int:
    index = RANKS.index(card[0]) + 1
    return index if index < 10 else 0


def hand_total(cards: list[Card]) -> int:
    return sum(map(card_value, cards)) % 10


def banker_draws(total: int, player_third: int | None) -> bool:
    if player_third is None:
        return total <= 5
    if total <= 2:
        return True
    return {
        3: player_third != 8,
        4: 2 <= player_third <= 7,
        5: 4 <= player_third <= 7,
        6: 6 <= player_third <= 7,
    }.get(total, False)


@dataclass(frozen=True)
class BaccaratResult:
    player: list[Card]
    banker: list[Card]

    @property
    def winner(self) -> str:
        p, b = hand_total(self.player), hand_total(self.banker)
        return "和局" if p == b else ("閒家" if p > b else "莊家")


def play_baccarat(cards: list[Card] | None = None) -> BaccaratResult:
    """cards 為發牌順序，只供測試指定牌局。"""
    deck = iter(cards if cards is not None else rng.sample(SHOE, 6))
    player, banker = [], []
    for _ in range(2):
        player.append(next(deck))
        banker.append(next(deck))
    if max(hand_total(player), hand_total(banker)) < 8:
        third = None
        if hand_total(player) <= 5:
            player.append(next(deck))
            third = card_value(player[-1])
        if banker_draws(hand_total(banker), third):
            banker.append(next(deck))
    return BaccaratResult(player, banker)


def baccarat_payout(winner: str, player: int, banker: int, tie: int) -> int:
    if winner == "和局":
        return tie * 9 + player + banker
    return player * 2 if winner == "閒家" else payout(banker, 195)
