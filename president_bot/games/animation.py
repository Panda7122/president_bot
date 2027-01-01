"""賭場動畫的畫面。

只負責把已經決定的結果拆成文字畫面，不影響輸贏。
每個函式回傳 [(畫面, 停留秒數), ...]，不含最後的結果畫面。
"""

import math

from . import casino as rules

Frames = list[tuple[str, float]]


def coin() -> Frames:
    return [(f"# 🪙 {side}\n硬幣翻轉中…", 0.5) for side in ("正面", "反面", "正面", "反面")]


def slots_grid(grid: list[str]) -> str:
    return "\n".join(f"# {' '.join(grid[row : row + 3])}" for row in (0, 3, 6))


def slots(grid: list[str]) -> Frames:
    """三直排由左到右逐一停下。"""

    def spin(stopped: int) -> str:
        moving = rules.rng.choices(list(rules.SLOT_SYMBOLS), k=9)
        return slots_grid([grid[i] if i % 3 < stopped else moving[i] for i in range(9)]) + "\n轉動中…"

    # 前兩排已有兩個相同、只差最後一格時，最後一排停久一點
    close = any(grid[a] == grid[b] for a, b, c in rules.SLOT_LINES if c % 3 == 2 and a % 3 != 2)
    return [(spin(0), 0.6), (spin(0), 0.6), (spin(1), 0.8), (spin(2), 1.5 if close else 0.8)]


def plinko_board(path: list[int], step: int) -> str:
    """畫出彈珠走了 step 步後的位置。只用 ASCII，避免各裝置字寬不同。"""
    rows = len(path)
    lines = []
    for row in range(rows + 1):
        line = [" "] * (rows * 2 + 1)
        for peg in range(row + 1):
            line[rows - row + peg * 2] = "." if row < rows else "_"
        if row == step:
            line[rows - row + sum(path[:row]) * 2] = "O"
        lines.append("".join(line).rstrip())
    return "```\n" + "\n".join(lines) + "\n```"


def plinko(path: list[int]) -> Frames:
    return [(plinko_board(path, step), 0.6) for step in range(0, len(path), 2)]


def baccarat_table(player: list[rules.Card], banker: list[rules.Card]) -> str:
    def hand(name: str, cards: list[rules.Card]) -> str:
        shown = " ".join(suit + rank for rank, suit in cards) or "—"
        return f"{name}：{shown}（{rules.hand_total(cards)} 點）"

    return f"{hand('閒家', player)}\n{hand('莊家', banker)}"


def baccarat(result: rules.BaccaratResult) -> Frames:
    p, b = result.player, result.banker
    steps = [(0, 0), (1, 0), (1, 1), (2, 1), (2, 2)]
    if len(p) == 3:
        steps.append((3, 2))
    if len(b) == 3:
        steps.append((len(p), 3))
    return [(f"{baccarat_table(p[:i], b[:j])}\n發牌中…", 0.8) for i, j in steps]


def rocket(multiplier: int, exploded: bool = False) -> str:
    """火箭往月球飛，約 10 倍時抵達畫面右側。"""
    width = 12
    at = min(width, int(math.log(max(multiplier, 100) / 100) / math.log(10) * width))
    return f"🌍{'·' * at}{'💥' if exploded else '🚀'}{'·' * (width - at)}🌕"
