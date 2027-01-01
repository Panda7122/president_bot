"""輪盤規則，不依賴 Discord。"""

from .casino import rng

RED = frozenset({1, 3, 5, 7, 9, 12, 14, 16, 18, 19, 21, 23, 25, 27, 30, 32, 34, 36})
# 名稱: (中獎號碼, 含本金的倍率)
OUTSIDE = {
    "紅": (RED, 200),
    "黑": (frozenset(range(1, 37)) - RED, 200),
    "單": (frozenset(range(1, 37, 2)), 200),
    "雙": (frozenset(range(2, 37, 2)), 200),
    "1–18": (frozenset(range(1, 19)), 200),
    "19–36": (frozenset(range(19, 37)), 200),
    "1–12": (frozenset(range(1, 13)), 300),
    "13–24": (frozenset(range(13, 25)), 300),
    "25–36": (frozenset(range(25, 37)), 300),
}
STRAIGHT = 3_600


def spin() -> int:
    return rng.randrange(37)


def multiplier(pick: str | int, number: int) -> int:
    """pick 為 OUTSIDE 的名稱，或 0 到 36 的單一號碼。"""
    if isinstance(pick, int):
        return STRAIGHT if pick == number else 0
    numbers, paid = OUTSIDE[pick]
    return paid if number in numbers else 0


def label(number: int) -> str:
    return f"{'🟢' if number == 0 else '🔴' if number in RED else '⚫'} {number}"
