"""日本立直麻將。役與符數由 mahjong 套件計算。"""

from mahjong.hand_calculating.hand import HandCalculator
from mahjong.hand_calculating.hand_config import HandConfig, OptionalRules
from mahjong.meld import Meld as LibMeld

from ..casino import rng
from .table import Action, Result, Round, Win
from .tiles import WINDS, counts, kind, waits

RULES = OptionalRules(has_open_tanyao=True, has_double_yakuman=False)
STICK = 1000
YAKU = {
    "Menzen Tsumo": "門前清自摸和", "Riichi": "立直", "Ippatsu": "一發", "Chankan": "搶槓", "Rinshan Kaihou": "嶺上開花",
    "Haitei Raoyue": "海底摸月", "Houtei Raoyui": "河底撈魚", "Double Riichi": "兩立直", "Pinfu": "平和", "Tanyao": "斷么九",
    "Iipeiko": "一盃口", "Yakuhai (haku)": "役牌 白", "Yakuhai (hatsu)": "役牌 發", "Yakuhai (chun)": "役牌 中",
    **{f"Yakuhai (seat wind {e})": f"自風 {w}" for e, w in zip(("east", "south", "west", "north"), WINDS)},
    **{f"Yakuhai (round wind {e})": f"場風 {w}" for e, w in zip(("east", "south", "west", "north"), WINDS)},
    "Sanshoku Doujun": "三色同順", "Ittsu": "一氣通貫", "Chantai": "混全帶么九", "Honroutou": "混老頭", "Toitoi": "對對和",
    "San Ankou": "三暗刻", "San Kantsu": "三槓子", "Sanshoku Doukou": "三色同刻", "Chiitoitsu": "七對子", "Shou Sangen": "小三元",
    "Honitsu": "混一色", "Junchan": "純全帶么九", "Ryanpeikou": "二盃口", "Chinitsu": "清一色", "Kokushi Musou": "國士無雙",
    "Chuuren Poutou": "九蓮寶燈", "Suu Ankou": "四暗刻", "Daisangen": "大三元", "Shousuushii": "小四喜", "Ryuuiisou": "綠一色",
    "Suu Kantsu": "四槓子", "Tsuu Iisou": "字一色", "Chinroutou": "清老頭", "Dai Suushii": "大四喜",
    "Kokushi Musou Juusanmen Matchi": "國士無雙十三面", "Suu Ankou Tanki": "四暗刻單騎", "Daburu Chuuren Poutou": "純正九蓮寶燈",
    "Tenhou": "天和", "Chiihou": "地和", "Dora": "寶牌", "Ura Dora": "裏寶牌",
}


class Riichi(Round):
    name = "日本麻將"
    sets, deal = 4, 13
    special = True
    start_score = 25_000
    bankrupt = True  # 有人低於 0 點就結束
    streak_name = "本場"

    def new_wall(self) -> list[int]:
        wall = list(range(136))
        rng.shuffle(wall)
        return wall

    def setup(self) -> None:
        # 王牌 14 張：4 張嶺上牌、5 張寶牌指示牌、5 張裏寶牌指示牌
        dead, self.wall = self.wall[-14:], self.wall[:-14]
        self.rinshan, self.indicators, self.hidden = dead[:4], dead[4:9], dead[9:]
        self.shown = 1
        self.riichi = [0] * 4  # 1 立直、2 兩立直
        self.ippatsu = [False] * 4
        self.missed = [False] * 4  # 同巡振聽；立直後會一直維持
        self.pending: int | None = None  # 剛宣告立直，還沒付 1,000 點

    def live(self) -> int:
        return len(self.wall)

    def replacement(self) -> int:
        self.wall.pop()  # 王牌固定 14 張，從牌牆尾端補一張
        return self.rinshan.pop(0)

    def can_kan(self) -> bool:
        return bool(self.live() and self.rinshan)

    def on_kan(self) -> None:
        self.shown += 1

    # ---------- 立直與振聽 ----------
    def on_draw(self, seat: int) -> None:
        if not self.riichi[seat]:
            self.missed[seat] = False

    def on_discard(self, seat: int, riichi: bool) -> None:
        self.ippatsu[seat] = riichi
        if not self.riichi[seat]:
            self.missed[seat] = False
        if riichi:
            self.riichi[seat] = 2 if self.untouched(seat) else 1
            self.pending = seat

    def on_call(self) -> None:
        self.ippatsu = [False] * 4

    def on_passed(self, missed: list[int]) -> None:
        for seat in missed:
            self.missed[seat] = True
        if self.pending is not None:
            self.scores[self.pending] -= STICK
            self.sticks += 1
            self.pending = None

    def furiten(self, seat: int) -> bool:
        own = {kind(d.tile) for d in self.rivers[seat]}
        return self.missed[seat] or not own.isdisjoint(self.waits(seat))

    def may_win_on(self, seat: int) -> bool:
        return not self.furiten(seat)

    def may_claim(self, seat: int) -> bool:
        return not self.riichi[seat]

    def turn_extras(self, seat: int) -> list[Action]:
        if self.riichi[seat] or not self.is_closed(seat) or self.scores[seat] < STICK or self.live() < 4:
            return []
        hand, result = counts(self.kinds(seat)), []
        for k in sorted(set(self.kinds(seat))):
            hand[k] -= 1
            if waits(hand, True):
                result.append(("riichi", k))
            hand[k] += 1
        return result

    def discards(self, seat: int) -> list[int]:
        return [kind(self.drawn)] if self.riichi[seat] else super().discards(seat)

    def kan_allowed(self, seat: int, k: int) -> bool:
        """立直後只能用剛摸到的牌暗槓，而且聽的牌不能改變。"""
        if not self.riichi[seat]:
            return True
        if k != kind(self.drawn):
            return False
        before = counts(self.kinds(seat))
        before[k] -= 1
        after = list(before)
        after[k] = 0
        return waits(before, True) == waits(after, True)

    def banned_after_call(self, seat: int, action: Action, tile: int) -> set[int]:
        """禁止食替：不能打出與吃碰相同的牌，或順子另一端的牌。"""
        k = kind(tile)
        banned = {k}
        if action[0] == "chi":
            other = k + 3 if k == action[1] else k - 3 if k == action[1] + 2 else k
            if other >= 0 and other // 9 == k // 9:
                banned.add(other)
        return banned

    # ---------- 計分 ----------
    def score(self, seat: int, tile: int, source: int | None) -> Win | None:
        tsumo, last = source is None, self.live() == 0
        first = tsumo and self.untouched(seat)
        melds = [
            LibMeld({"chi": LibMeld.CHI, "pon": LibMeld.PON, "added": LibMeld.SHOUMINKAN}.get(m.type, LibMeld.KAN), m.tiles, m.type != "closed")
            for m in self.melds[seat]
        ]
        tiles = [*self.hands[seat], *([] if tsumo else [tile]), *(t for m in self.melds[seat] for t in m.tiles)]
        replaced = tsumo and self.replaced
        answer = HandCalculator.estimate_hand_value(
            tiles, tile, melds, self.indicators[: self.shown],
            HandConfig(
                is_tsumo=tsumo, is_riichi=self.riichi[seat] == 1, is_daburu_riichi=self.riichi[seat] == 2, is_ippatsu=self.ippatsu[seat],
                is_rinshan=replaced, is_chankan=self.robbing, is_haitei=tsumo and last and not replaced,
                is_houtei=not tsumo and last and not self.robbing, is_tenhou=first and seat == self.dealer,
                is_chiihou=first and seat != self.dealer, player_wind=27 + self.wind(seat), round_wind=27 + self.round_wind, options=RULES,
            ),
            ura_dora_indicators=self.hidden[: self.shown] if self.riichi[seat] else None,
        )
        if answer.error or not answer.cost:
            return None
        deltas, main, other = [0] * 4, answer.cost["main"], answer.cost["additional"]
        for payer in range(4):
            if payer == seat or not tsumo and payer != source:
                continue
            if tsumo:
                paid = (main if self.dealer in (seat, payer) else other) + 100 * self.streak
            else:
                paid = main + 300 * self.streak
            deltas[payer] -= paid
            deltas[seat] += paid
        yakuman = any(y.is_yakuman for y in answer.yaku)
        lines = [self.describe(y, answer.is_open_hand, yakuman) for y in answer.yaku]
        level = {"mangan": "滿貫", "haneman": "跳滿", "baiman": "倍滿", "sanbaiman": "三倍滿"}.get(answer.cost["yaku_level"], "")
        title = "役滿" if yakuman else f"{answer.han} 翻 {answer.fu} 符" + (f"・{level}" if level else "")
        if not yakuman and answer.han >= 13:
            title = f"{answer.han} 翻・累計役滿"
        return Win(seat, source, tile, title, lines, deltas)

    @staticmethod
    def describe(yaku, opened: bool, yakuman: bool) -> str:
        name = YAKU.get(yaku.name, yaku.name)
        return name if yakuman else f"{name} {yaku.han_open if opened else yaku.han_closed} 翻"

    def finish(self, wins: list[Win]) -> Result:
        if wins[0].source is not None:
            # 本場費與立直棒只給放槍者之後最近的贏家
            for win in wins[1:]:
                win.deltas[win.seat] -= 300 * self.streak
                win.deltas[win.source] += 300 * self.streak
        if self.sticks:
            wins[0].deltas[wins[0].seat] += STICK * self.sticks
            wins[0].lines.append(f"收回立直棒 {STICK * self.sticks:,} 點")
            self.sticks = 0
        return super().finish(wins)

    def exhausted(self) -> Result:
        ready = [s for s in range(4) if self.waits(s)]
        deltas = [0] * 4
        if 0 < len(ready) < 4:
            for s in range(4):
                deltas[s] = 3000 // len(ready) if s in ready else -3000 // (4 - len(ready))
        return Result(deltas=deltas, tenpai=ready, dealer_stays=self.dealer in ready)
