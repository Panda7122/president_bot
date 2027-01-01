"""台灣十六張麻將。"""

from ..casino import rng
from .table import Result, Round, Win
from .tiles import WINDS, counts, divisions, kind, waits

BASE, PER_TAI = 300, 100
RESERVED = 16  # 牌牆最後留下的張數


class Taiwan(Round):
    name = "台灣麻將"
    sets, deal = 5, 16
    start_score = 0
    bankrupt = False
    streak_name = "連莊"

    def new_wall(self) -> list[int]:
        wall = list(range(144))
        rng.shuffle(wall)
        return wall

    def live(self) -> int:
        return max(0, len(self.wall) - RESERVED)

    def replacement(self) -> int:
        return self.wall.pop()

    def settle_flowers(self, seat: int) -> None:
        hand = self.hands[seat]
        while flower := next((t for t in hand if t >= 136), None):
            hand.remove(flower)
            self.flowers[seat].append(flower)
            hand.append(self.replacement())

    def exhausted(self) -> Result:
        return Result(dealer_stays=True)

    def score(self, seat: int, tile: int, source: int | None) -> Win:
        tai = self.tai(seat, tile, source)
        total = sum(n for _, n in tai)
        # 莊家與其他家之間的輸贏，另外加莊家台與連莊台
        dealer_tai = 1 + 2 * self.streak
        deltas = [0] * 4
        for payer in [source] if source is not None else [s for s in range(4) if s != seat]:
            extra = dealer_tai if self.dealer in (seat, payer) else 0
            paid = BASE + PER_TAI * (total + extra)
            deltas[payer] -= paid
            deltas[seat] += paid
        lines = [f"{name} {n} 台" for name, n in tai]
        if seat == self.dealer or source in (None, self.dealer):
            who = "" if seat == self.dealer else "（只向莊家收）"
            lines.append(f"莊家{f'連 {self.streak} 拉 {self.streak}' if self.streak else ''} {dealer_tai} 台{who}")
        if seat == self.dealer:
            total += dealer_tai
        return Win(seat, source, tile, f"{total} 台", lines, deltas)

    def tai(self, seat: int, tile: int, source: int | None) -> list[tuple[str, int]]:
        """不含莊家台。同一手牌有多種拆法時取台數最多的。"""
        hand = counts([*self.kinds(seat), *([kind(tile)] if source is not None else [])])
        before = list(hand)
        before[kind(tile)] -= 1
        single = len(waits(before, False)) == 1
        common = self.common_tai(seat, source)
        return max(
            (common + self.shape_tai(seat, pair, groups, kind(tile), source, single) for pair, groups in divisions(hand)),
            key=lambda tai: sum(n for _, n in tai),
        )

    def common_tai(self, seat: int, source: int | None) -> list[tuple[str, int]]:
        """與拆法無關的台。"""
        tai, closed = [], self.is_closed(seat)
        if source is None and self.untouched(seat):
            tai.append(("天胡" if seat == self.dealer else "地胡", 16))
        elif source is None:
            tai.append(("門清自摸", 3) if closed else ("自摸", 1))
        elif closed:
            tai.append(("門清", 1))
        if source is None and self.replaced:
            tai.append(("槓上開花", 1))
        elif self.robbing:
            tai.append(("搶槓", 1))
        elif self.live() == 0:
            tai.append(("海底撈月", 1) if source is None else ("河底撈魚", 1))
        flowers = {t - 136 for t in self.flowers[seat]}
        if len(flowers) == 8:
            tai.append(("八仙過海", 8))
        else:
            for start, title in ((0, "春夏秋冬"), (4, "梅蘭竹菊")):
                if flowers >= set(range(start, start + 4)):
                    tai.append((f"花槓（{title}）", 2))
                elif start + self.wind(seat) in flowers:
                    tai.append((f"正花（{title[self.wind(seat)]}）", 1))
        return tai

    def shape_tai(self, seat, pair: int, groups, won: int, source, single: bool) -> list[tuple[str, int]]:
        tai: list[tuple[str, int]] = []
        melds = self.melds[seat]
        runs = [g for g in groups if g[0] != g[1]] + [m for m in melds if m.type == "chi"]
        concealed = [g[0] for g in groups if g[0] == g[1]]
        triplets = concealed + [m.kind for m in melds if m.type != "chi"]
        hidden = len(concealed) + sum(m.type == "closed" for m in melds)
        # 胡別人的牌才湊成的刻子不算暗刻；若這張牌也能算在順子或將眼，就當作用在那裡
        if source is not None and won in concealed and won != pair and not any(won in g for g in groups if g[0] != g[1]):
            hidden -= 1
        called = sum(m.type != "closed" for m in melds)
        first_draw = source is None and self.untouched(seat)

        if called == 5:
            tai.append(("全求", 2) if source is not None else ("半求", 1))
        elif single and not first_draw:
            tai.append(("獨聽", 1))
        if not triplets and pair < 27 and not self.flowers[seat] and source is not None and not single:
            tai.append(("平胡", 2))

        kinds = [pair, *triplets, *(g[0] if isinstance(g, tuple) else g.kind for g in runs)]
        suits, honors = {k // 9 for k in kinds if k < 27}, any(k >= 27 for k in kinds)
        if not suits:
            tai.append(("字一色", 16))
        elif len(suits) == 1:
            tai.append(("混一色", 4) if honors else ("清一色", 8))
        if not runs and suits:
            tai.append(("碰碰胡", 4))
        if hidden >= 3:
            tai.append({3: ("三暗刻", 2), 4: ("四暗刻", 5), 5: ("五暗刻", 8)}[hidden])

        winds = [k for k in triplets if 27 <= k <= 30]
        dragons = [k for k in triplets if k >= 31]
        if len(winds) == 4:
            tai.append(("大四喜", 16))
        elif len(winds) == 3 and 27 <= pair <= 30:
            tai.append(("小四喜", 8))
        else:
            tai += [(f"圈風（{WINDS[self.round_wind]}）", 1)] * (27 + self.round_wind in winds)
            tai += [(f"門風（{WINDS[self.wind(seat)]}）", 1)] * (27 + self.wind(seat) in winds)
        if len(dragons) == 3:
            tai.append(("大三元", 8))
        elif len(dragons) == 2 and pair >= 31:
            tai.append(("小三元", 4))
        else:
            tai += [(f"三元牌（{'白發中'[k - 31]}）", 1) for k in dragons]
        return tai
