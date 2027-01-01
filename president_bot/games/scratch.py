"""刮刮樂款式與畫面，不依賴 Discord。"""

from dataclasses import dataclass

from .casino import rng


@dataclass(frozen=True)
class Edition:
    name: str
    price: int
    tickets: int  # 發行張數
    prizes: dict[int, int]  # 獎金: 張數
    style: str

    @property
    def win_rate(self) -> float:
        return sum(self.prizes.values()) / self.tickets

    @property
    def top(self) -> int:
        return max(self.prizes)


EDITIONS = {
    e.name: e
    for e in (
        Edition("好運一百", 100, 20_000, {50_000: 2, 1_000: 60, 500: 200, 200: 1_000, 100: 8_740}, "相同金額"),
        Edition("大三元", 200, 50_000, {2_000_000: 1, 10_000: 20, 1_000: 500, 500: 2_000, 200: 14_479}, "對號碼"),
        Edition("海底尋寶", 300, 50_000, {3_000_000: 1, 10_000: 30, 1_000: 900, 600: 2_000, 300: 15_069}, "井字連線"),
        Edition("人人有獎", 500, 50_000, {3_000_000: 1, 10_000: 50, 1_000: 4_000, 500: 10_000, 100: 35_949}, "比大小"),
        Edition(
            "大吉大利", 1_000, 80_000,
            {12_000_000: 1, 100_000: 20, 5_000: 800, 2_000: 3_000, 1_000: 12_000, 500: 40_179}, "對號碼",
        ),
        Edition(
            "超級紅包", 2_000, 80_000,
            {20_000_000: 1, 1_000_000: 8, 10_000: 800, 4_000: 4_000, 2_000: 16_000, 500: 34_391}, "相同金額",
        ),
    )
}
LINES = ((0, 1, 2), (3, 4, 5), (6, 7, 8), (0, 3, 6), (1, 4, 7), (2, 5, 8), (0, 4, 8), (2, 4, 6))


@dataclass(frozen=True)
class Card:
    header: str
    cells: list[str]


def draw_prize(edition: Edition, remaining: dict[int, int]) -> int:
    """依剩餘張數抽出獎金，0 為沒中。remaining 含 0 的張數。"""
    return rng.choices(list(remaining), list(remaining.values()))[0]


def full_stock(edition: Edition) -> dict[int, int]:
    return {**edition.prizes, 0: edition.tickets - sum(edition.prizes.values())}


def make_card(edition: Edition, prize: int) -> Card:
    """依已決定的獎金，產生符合該玩法的票面。"""
    amounts = sorted(edition.prizes)
    if edition.style == "相同金額":
        cells = [prize] * 3 if prize else []
        pool = [a for a in amounts if a != prize] * 2
        cells += rng.sample(pool, 9 - len(cells))
        rng.shuffle(cells)
        return Card("刮出 3 個相同金額即可獲得該獎金", [f"{c:,}" for c in cells])
    if edition.style == "對號碼":
        numbers = rng.sample(range(1, 40), 11)
        winning, mine = numbers[:2], numbers[2:]
        cells = [(n, rng.choice(amounts)) for n in mine]
        if prize:
            cells[rng.randrange(9)] = (rng.choice(winning), prize)
        header = f"中獎號碼：**{winning[0]:02d}**、**{winning[1]:02d}**\n任一號碼相同，即得該號碼的獎金"
        return Card(header, [f"{n:02d}｜{a:,}" for n, a in cells])
    if edition.style == "比大小":
        rounds = []
        for i in range(6):
            high, low = sorted(rng.sample(range(1, 14), 2), reverse=True)
            win = prize and i == 0
            you, dealer = (high, low) if win else (low, high)
            rounds.append(f"你 {you}：莊 {dealer}｜{prize if win else rng.choice(amounts):,}")
        rng.shuffle(rounds)
        return Card("任一局你的點數大於莊家，即得該局獎金", rounds)
    # 井字連線
    while True:
        cells = [rng.choice("⭐🌀") for _ in range(9)]
        stars = sum(all(cells[i] == "⭐" for i in line) for line in LINES)
        if stars == (1 if prize else 0):
            break
    return Card(f"3 個 ⭐ 連成一線即可中獎\n本張獎金：**{prize or rng.choice(amounts):,}** 元", cells)
