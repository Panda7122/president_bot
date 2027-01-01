"""擲骰。"""

import re
from dataclasses import dataclass

from ..games.casino import rng
from ..wallet import UserError

TERM = re.compile(r"([+-])(?:(\d*)d(\d+)(?:k([hl])(\d+))?|(\d+))")
MAX_DICE, MAX_SIDES, MAX_TERMS = 100, 1_000, 10


class DiceError(UserError):
    pass


@dataclass(frozen=True)
class Roll:
    total: int
    detail: str
    natural: int | None  # 只擲一顆 d20 時的點數


def d(sides: int) -> int:
    return rng.randrange(sides) + 1


def roll(text: str) -> Roll:
    """例如 2d6+3、d20、4d6kh3（四顆取最高三顆）。"""
    clean = re.sub(r"\s+", "", text.lower())
    clean = clean if clean[:1] in ("+", "-") else f"+{clean}"
    terms = list(TERM.finditer(clean))
    if not terms or "".join(t[0] for t in terms) != clean or len(terms) > MAX_TERMS:
        raise DiceError("看不懂這個骰子，請輸入像 2d6+3、d20 或 4d6kh3（取最高三顆）。")
    total, parts, natural, count = 0, [], None, 0
    for sign, number, sides, keep, kept, flat in (t.groups() for t in terms):
        factor = 1 if sign == "+" else -1
        if flat:
            value, shown = int(flat), flat
        else:
            n, size = int(number or 1), int(sides)
            count += n
            if not (1 <= n and count <= MAX_DICE and 1 <= size <= MAX_SIDES) or (keep and not 1 <= int(kept) <= n):
                raise DiceError(f"最多 {MAX_DICE} 顆骰子，每顆最多 {MAX_SIDES:,} 面，保留的數量不能超過骰子數。")
            rolls = [d(size) for _ in range(n)]
            chosen = sorted(rolls, reverse=keep != "l")[:int(kept)] if keep else rolls
            value, shown = sum(chosen), f"{n}d{size}[{', '.join(map(str, rolls))}]" + (f" 取 {value_list(chosen)}" if keep else "")
            natural = rolls[0] if n == 1 and size == 20 else natural
        total += factor * value
        parts.append(("" if sign == "+" and not parts else f"{sign} ") + shown)
    return Roll(total, " ".join(parts), natural if count == 1 else None)


def value_list(values: list[int]) -> str:
    return "、".join(map(str, values))


def d20(advantage: int = 0) -> int:
    """advantage 大於 0 為優勢（擲兩次取高），小於 0 為劣勢（取低）。"""
    first = d(20)
    if not advantage:
        return first
    return (max if advantage > 0 else min)(first, d(20))
