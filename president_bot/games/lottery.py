"""彩票規則，比照台灣彩券，不依賴 Discord。"""

from dataclasses import dataclass
from datetime import datetime, time, timedelta

from ..wallet import TAIPEI
from .casino import rng

SALES_CLOSE = time(20, 0)
DRAW_TIME = time(20, 30)


@dataclass(frozen=True)
class Lottery:
    name: str
    price: int
    top: int  # 第一區最大號碼
    picks: int
    weekdays: frozenset[int]  # 0 為星期一
    tiers: dict[tuple[int, bool], tuple[str, int]]  # (對中數, 特別號): (獎項, 固定獎金；0 為均分)
    second_top: int = 0  # 第二區最大號碼，0 為沒有
    bonus: bool = False  # 是否從剩餘號碼開出特別號
    pool_rate: int = 0  # 總獎金佔銷售額的百分比
    shares: dict[str, float] | None = None  # 均分獎項的分配比例（暫定）


LOTTERIES = {
    g.name: g
    for g in (
        Lottery(
            "威力彩", 100, 38, 6, frozenset({0, 3}),
            {
                (6, True): ("頭獎", 0), (6, False): ("貳獎", 0), (5, True): ("參獎", 150_000),
                (5, False): ("肆獎", 20_000), (4, True): ("伍獎", 4_000), (4, False): ("陸獎", 800),
                (3, True): ("柒獎", 400), (2, True): ("捌獎", 200), (3, False): ("玖獎", 100), (1, True): ("普獎", 100),
            },
            second_top=8, pool_rate=55, shares={"頭獎": 0.89, "貳獎": 0.11},
        ),
        Lottery(
            "大樂透", 50, 49, 6, frozenset({1, 4}),
            {
                (6, False): ("頭獎", 0), (5, True): ("貳獎", 0), (5, False): ("參獎", 0), (4, True): ("肆獎", 0),
                (4, False): ("伍獎", 2_000), (3, True): ("陸獎", 1_000), (2, True): ("柒獎", 400), (3, False): ("普獎", 400),
            },
            bonus=True, pool_rate=56, shares={"頭獎": 0.82, "貳獎": 0.065, "參獎": 0.07, "肆獎": 0.045},
        ),
        Lottery(
            "今彩539", 50, 39, 5, frozenset(range(6)),
            {
                (5, False): ("頭獎", 8_000_000), (4, False): ("貳獎", 20_000),
                (3, False): ("參獎", 300), (2, False): ("肆獎", 50),
            },
        ),
    )
}
JACKPOT_539_CAP = 24_000_000


def draw_moment(date: str) -> datetime:
    return datetime.combine(datetime.fromisoformat(date).date(), DRAW_TIME, TAIPEI)


def next_draw(game: Lottery, now: datetime) -> str:
    """現在購買會對應到哪一期，回傳開獎日期。開獎日 20:00 起算入下一期。"""
    now = now.astimezone(TAIPEI)
    day = now.date() + timedelta(days=now.time() >= SALES_CLOSE)
    while day.weekday() not in game.weekdays:
        day += timedelta(days=1)
    return day.isoformat()


def quick_pick(game: Lottery) -> tuple[list[int], int]:
    numbers = sorted(rng.sample(range(1, game.top + 1), game.picks))
    return numbers, rng.randint(1, game.second_top) if game.second_top else 0


def draw(game: Lottery) -> tuple[list[int], int]:
    """開獎，第二個值為第二區號碼或特別號。"""
    if game.bonus:
        *numbers, special = rng.sample(range(1, game.top + 1), game.picks + 1)
        return sorted(numbers), special
    return quick_pick(game)


def parse(game: Lottery, text: str) -> tuple[list[int], int]:
    """解析玩家輸入的號碼，不合法時丟出含原因的 ValueError。"""
    try:
        values = [int(part) for part in text.replace(",", " ").replace("，", " ").replace("+", " ").split()]
    except ValueError:
        raise ValueError("號碼請用空格分開，例如 `3 8 15 21 30 36`。") from None
    extra = 1 if game.second_top else 0
    if len(values) != game.picks + extra:
        hint = f"，最後再加 1 個第二區號碼（1–{game.second_top}）" if extra else ""
        raise ValueError(f"{game.name}要選 {game.picks} 個號碼（1–{game.top}）{hint}。")
    special = values.pop() if extra else 0
    if len(set(values)) != game.picks or not all(1 <= v <= game.top for v in values):
        raise ValueError(f"號碼必須是 1 到 {game.top}，而且不能重複。")
    if extra and not 1 <= special <= game.second_top:
        raise ValueError(f"第二區號碼必須是 1 到 {game.second_top}。")
    return sorted(values), special


def tier(game: Lottery, mine: list[int], my_special: int, drawn: list[int], special: int) -> str | None:
    hits = len(set(mine) & set(drawn))
    if game.second_top:
        matched = my_special == special
    else:
        matched = game.bonus and special in mine
    found = game.tiers.get((hits, matched))
    if found is None and game.bonus:
        found = game.tiers.get((hits, False))  # 特別號不影響的獎項，例如頭獎
    return found[0] if found else None


def prizes(game: Lottery, winners: dict[str, int], sales: int, carried: dict[str, int]) -> tuple[dict[str, int], dict[str, int]]:
    """計算每注獎金與累積到下期的獎池。winners 為各獎項的中獎注數。"""
    fixed = {name: amount for name, amount in game.tiers.values() if amount}
    each = {name: fixed[name] for name in winners if name in fixed}
    if not game.shares:
        if winners.get("頭獎", 0) * fixed["頭獎"] > JACKPOT_539_CAP:
            each["頭獎"] = JACKPOT_539_CAP // winners["頭獎"]
        return each, {}
    spent = sum(fixed[name] * n for name, n in winners.items() if name in fixed)
    left = max(0, sales * game.pool_rate // 100 - spent)
    pools = {}
    for name, share in game.shares.items():
        pool = carried.get(name, 0) + int(left * share)
        if winners.get(name):
            each[name] = pool // winners[name]
            pool = 0
        pools[name] = pool
    return each, pools
