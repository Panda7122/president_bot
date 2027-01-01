"""一局麻將的流程：摸牌、打牌、吃碰槓胡。不含計分，也不依賴 Discord。

座位是 0–3，依序輪流。動作是 tuple，只有出現在 options[座位] 的動作才能執行：
  輪到自己：("discard", 種類)、("riichi", 種類)、("kan", 種類)、("win",)
  別人打牌：("win",)、("pon",)、("kan", 種類)、("chi", 順子最小的種類)、("pass",)
"""

from dataclasses import dataclass, field

from ..casino import rng
from .tiles import KINDS, NAMES, WINDS, counts, is_complete, kind, waits

Action = tuple
PRIORITY = {"win": 3, "pon": 2, "kan": 2, "chi": 1, "pass": 0}


@dataclass
class Meld:
    type: str  # chi、pon、kan（明槓）、added（加槓）、closed（暗槓）
    tiles: list[int]
    source: int | None = None  # 從哪一家拿的

    @property
    def kind(self) -> int:
        return kind(min(self.tiles))

    @property
    def is_kan(self) -> bool:
        return len(self.tiles) == 4


@dataclass
class Discard:
    tile: int
    riichi: bool = False
    called: bool = False  # 被別人拿走


@dataclass
class Win:
    seat: int
    source: int | None  # 放槍的座位，None 是自摸
    tile: int
    title: str  # 例如「5 台」「3 翻 40 符」
    lines: list[str]
    deltas: list[int]


@dataclass
class Result:
    wins: list[Win] = field(default_factory=list)  # 空的代表流局
    deltas: list[int] = field(default_factory=lambda: [0] * 4)
    tenpai: list[int] = field(default_factory=list)  # 流局時聽牌的座位（日本麻將）
    dealer_stays: bool = False


class Round:
    """一局。子類別決定牌數、計分與各自的特殊規則。"""

    name = ""
    sets = 0  # 胡牌需要的面子數
    deal = 0
    special = False  # 是否接受七對子與國士無雙

    def __init__(self, scores: list[int], dealer: int = 0, round_wind: int = 0, streak: int = 0, sticks: int = 0, wall=None):
        self.scores = scores  # 直接修改
        self.dealer, self.round_wind, self.streak, self.sticks = dealer, round_wind, streak, sticks
        self.wall: list[int] = list(wall) if wall else self.new_wall()
        self.setup()
        self.hands: list[list[int]] = [[] for _ in range(4)]
        self.melds: list[list[Meld]] = [[] for _ in range(4)]
        self.rivers: list[list[Discard]] = [[] for _ in range(4)]
        self.flowers: list[list[int]] = [[] for _ in range(4)]
        self.drawn: int | None = None
        self.turn = dealer
        self.offered: tuple[int, int] | None = None  # 等待吃碰槓胡的 (座位, 牌)
        self.robbing = False  # offered 是加槓的牌
        self.replaced = False  # 剛摸的是槓後補牌
        self.calls = 0
        self.options: dict[int, list[Action]] = {}
        self.answers: dict[int, Action] = {}
        self.result: Result | None = None
        self.step = 0  # 局面每改變一次就加一
        order = [(dealer + i) % 4 for i in range(4)]
        for seat in order:
            self.hands[seat] = [self.wall.pop(0) for _ in range(self.deal)]
        for seat in order:
            self.settle_flowers(seat)
            self.hands[seat].sort()
        self.draw(dealer)

    # ---------- 各規則自行決定 ----------
    def new_wall(self) -> list[int]:
        raise NotImplementedError

    def setup(self) -> None: ...

    def live(self) -> int:
        """還能摸幾張。"""
        raise NotImplementedError

    def replacement(self) -> int:
        """槓或補花後補的牌。"""
        raise NotImplementedError

    def score(self, seat: int, tile: int, source: int | None) -> Win | None:
        """計算胡牌，不符合胡牌條件時回傳 None。"""
        raise NotImplementedError

    def exhausted(self) -> Result:
        raise NotImplementedError

    def can_kan(self) -> bool:
        return self.live() > 0

    def turn_extras(self, seat: int) -> list[Action]:
        return []

    def settle_flowers(self, seat: int) -> None: ...

    def on_draw(self, seat: int) -> None: ...

    def on_discard(self, seat: int, riichi: bool) -> None: ...

    def on_call(self) -> None: ...

    def on_kan(self) -> None: ...

    def on_passed(self, missed: list[int]) -> None:
        """missed 是聽這張牌卻沒有胡的座位。"""

    def may_claim(self, seat: int) -> bool:
        return True

    def may_win_on(self, seat: int) -> bool:
        return True

    def banned_after_call(self, seat: int, action: Action, tile: int) -> set[int]:
        """吃碰後不能立刻打出的種類。"""
        return set()

    def finish(self, wins: list[Win]) -> Result:
        result = Result(wins, dealer_stays=any(w.seat == self.dealer for w in wins))
        for win in wins:
            result.deltas = [a + b for a, b in zip(result.deltas, win.deltas)]
        return result

    # ---------- 查詢 ----------
    def wind(self, seat: int) -> int:
        return (seat - self.dealer) % 4

    def kinds(self, seat: int) -> list[int]:
        return [kind(t) for t in self.hands[seat]]

    def waits(self, seat: int) -> tuple[int, ...]:
        """聽的牌。手上多一張（輪到自己）時是空的。"""
        if len(self.hands[seat]) % 3 != 1:
            return ()
        return waits(counts(self.kinds(seat)), self.special)

    def is_closed(self, seat: int) -> bool:
        return all(m.type == "closed" for m in self.melds[seat])

    def waiting(self) -> list[int]:
        """還沒決定的座位。"""
        return [s for s in self.options if s not in self.answers]

    def untouched(self, seat: int) -> bool:
        """自己還沒打過牌，也沒有人吃碰槓。"""
        return not self.rivers[seat] and not self.calls

    # ---------- 流程 ----------
    def draw(self, seat: int, replaced: bool = False) -> None:
        self.offered, self.robbing = None, False
        if not replaced and self.live() <= 0:
            self.close(self.exhausted())
            return
        self.turn, self.replaced = seat, replaced
        self.hands[seat].append(self.replacement() if replaced else self.wall.pop(0))
        self.settle_flowers(seat)
        self.drawn = self.hands[seat][-1]
        self.on_draw(seat)
        self.ask({seat: self.turn_options(seat)})

    def ask(self, options: dict[int, list[Action]]) -> None:
        self.options, self.answers = options, {}
        self.step += 1

    def turn_options(self, seat: int) -> list[Action]:
        hand = counts(self.kinds(seat))
        result: list[Action] = []
        if is_complete(hand, self.special) and self.score(seat, self.drawn, None):
            result.append(("win",))
        extras = self.turn_extras(seat)
        if self.can_kan():
            pons = {m.kind for m in self.melds[seat] if m.type == "pon"}
            result += [("kan", k) for k in range(KINDS) if (hand[k] == 4 or hand[k] and k in pons) and self.kan_allowed(seat, k)]
        return result + extras + [("discard", k) for k in self.discards(seat)]

    def kan_allowed(self, seat: int, k: int) -> bool:
        return True

    def discards(self, seat: int) -> list[int]:
        return sorted(set(self.kinds(seat)))

    def act(self, seat: int, action: Action) -> None:
        if seat not in self.waiting():
            raise ValueError("現在沒有輪到你。")
        if action not in self.options[seat]:
            raise ValueError("現在不能這樣做。")
        if self.offered:
            self.answers[seat] = action
            self.resolve()
        elif action[0] == "win":
            self.close(self.finish([self.score(seat, self.drawn, None)]))
        elif action[0] == "kan":
            self.declare_kan(seat, action[1])
        else:
            self.discard(seat, action[1], action[0] == "riichi")

    def remove(self, seat: int, k: int, n: int) -> list[int]:
        taken = [t for t in self.hands[seat] if kind(t) == k][:n]
        for t in taken:
            self.hands[seat].remove(t)
        return taken

    def discard(self, seat: int, k: int, riichi: bool) -> None:
        if self.drawn is not None and kind(self.drawn) == k:
            tile = self.drawn
            self.hands[seat].remove(tile)
        else:
            tile = self.remove(seat, k, 1)[0]
        self.hands[seat].sort()
        self.drawn = None
        self.on_discard(seat, riichi)
        self.rivers[seat].append(Discard(tile, riichi))
        self.offer(seat, tile)

    def offer(self, seat: int, tile: int, robbing: bool = False) -> None:
        """讓其他三家決定要不要這張牌。"""
        self.offered, self.robbing = (seat, tile), robbing
        k, options = kind(tile), {}
        self.hopeful = []
        for other in ((seat + i) % 4 for i in (1, 2, 3)):
            found: list[Action] = []
            if k in self.waits(other):
                self.hopeful.append(other)
                if self.may_win_on(other) and self.score(other, tile, seat):
                    found.append(("win",))
            if not robbing and self.live() > 0 and self.may_claim(other):
                found += self.calls_for(other, tile, next_seat=other == (seat + 1) % 4)
            if found:
                options[other] = found + [("pass",)]
        self.ask(options)
        if not options:
            self.resolve()

    def calls_for(self, seat: int, tile: int, next_seat: bool) -> list[Action]:
        k, hand = kind(tile), counts(self.kinds(seat))
        found: list[Action] = []
        if hand[k] >= 2:
            found.append(("pon",))
        if hand[k] >= 3 and self.can_kan():
            found.append(("kan", k))
        if next_seat and k < 27:
            for low in range(k - 2, k + 1):
                if low >= 0 and low // 9 == k // 9 == (low + 2) // 9 and all(hand[x] for x in range(low, low + 3) if x != k):
                    found.append(("chi", low))
        # 吃碰後必須有牌可以打
        return [a for a in found if a[0] == "kan" or self.left_after(seat, a, tile) - self.banned_after_call(seat, a, tile)]

    def left_after(self, seat: int, action: Action, tile: int) -> set[int]:
        hand, k = counts(self.kinds(seat)), kind(tile)
        used = [k, k] if action[0] == "pon" else [x for x in range(action[1], action[1] + 3) if x != k]
        for x in used:
            hand[x] -= 1
        return {x for x in range(KINDS) if hand[x]}

    def resolve(self) -> None:
        """所有人都決定，或剩下的人不可能搶贏時，執行優先權最高的動作。"""
        best = max((PRIORITY[a[0]] for a in self.answers.values()), default=0)
        for seat in self.waiting():
            possible = max(PRIORITY[a[0]] for a in self.options[seat])
            if possible > best or possible == 3:  # 可以多人同時胡，必須等所有人決定
                return
        source, tile = self.offered
        winners = [s for s, a in self.answers.items() if a[0] == "win"]
        if winners:
            winners.sort(key=lambda s: (s - source) % 4)
            self.close(self.finish([self.score(s, tile, source) for s in winners]))
            return
        self.on_passed(self.hopeful)
        if self.robbing:
            self.take_replacement(source)
            return
        caller = next((s for s, a in self.answers.items() if best and PRIORITY[a[0]] == best), None)
        if caller is None:
            self.draw((source + 1) % 4)
        else:
            self.call(caller, self.answers[caller], source, tile)

    def call(self, seat: int, action: Action, source: int, tile: int) -> None:
        k = kind(tile)
        banned = set() if action[0] == "kan" else self.banned_after_call(seat, action, tile)
        self.rivers[source][-1].called = True
        if action[0] == "chi":
            tiles = [self.remove(seat, x, 1)[0] for x in range(action[1], action[1] + 3) if x != k]
        else:
            tiles = self.remove(seat, k, 3 if action[0] == "kan" else 2)
        self.melds[seat].append(Meld(action[0], sorted([*tiles, tile]), source))
        self.calls += 1
        self.on_call()
        self.offered, self.turn, self.drawn = None, seat, None
        if action[0] == "kan":
            self.take_replacement(seat)
        else:
            self.ask({seat: [("discard", x) for x in self.discards(seat) if x not in banned]})

    def declare_kan(self, seat: int, k: int) -> None:
        self.calls += 1
        tiles = self.remove(seat, k, 4)
        self.hands[seat].sort()
        self.drawn = None
        if len(tiles) == 4:
            self.melds[seat].append(Meld("closed", tiles))
            self.on_call()
            self.take_replacement(seat)
            return
        meld = next(m for m in self.melds[seat] if m.type == "pon" and m.kind == k)
        meld.type = "added"
        meld.tiles = sorted(meld.tiles + tiles)
        self.offer(seat, tiles[0], robbing=True)

    def take_replacement(self, seat: int) -> None:
        if self.robbing:  # 沒有人搶槓，這時才算開槓成功
            self.on_call()
        self.on_kan()
        self.draw(seat, replaced=True)

    def close(self, result: Result) -> None:
        for i, delta in enumerate(result.deltas):
            self.scores[i] += delta
        self.result, self.options = result, {}
        self.step += 1

    def auto(self, seat: int) -> Action:
        """逾時的處理：打出剛摸的牌，或略過。"""
        options = self.options[seat]
        if ("pass",) in options:
            return ("pass",)
        if self.drawn is not None and ("discard", kind(self.drawn)) in options:
            return ("discard", kind(self.drawn))
        return options[-1]


def describe(action: Action, tile: int | None = None) -> str:
    """按鈕上的文字。"""
    if action[0] == "chi":
        return "吃 " + "".join(NAMES[k][0] for k in range(action[1], action[1] + 3)) + NAMES[action[1]][1]
    if action[0] == "kan":
        return f"槓 {NAMES[action[1]]}"
    return {"pon": "碰", "pass": "過", "win": "胡" if tile is not None else "自摸"}[action[0]]


class Game:
    """由多局組成的一場。laps 是打幾圈，0 代表只打一局。"""

    def __init__(self, rules: type[Round], laps: int):
        self.rules, self.laps = rules, laps
        self.scores = [rules.start_score] * 4
        self.number = 0  # 已經換過幾次莊
        self.streak = self.sticks = 0
        self.over = False
        self.round: Round = self.deal()

    def deal(self) -> Round:
        return self.rules(self.scores, self.number % 4, self.number // 4, self.streak, self.sticks)

    @property
    def title(self) -> str:
        text = f"{WINDS[self.number // 4]}風 {self.number % 4 + 1} 局"
        return text + (f"・{self.rules.streak_name} {self.streak}" if self.streak else "")

    def ranking(self) -> list[int]:
        return sorted(range(4), key=lambda s: -self.scores[s])

    def advance(self) -> None:
        """一局結束後，開始下一局或結束整場。"""
        result = self.round.result
        self.sticks = self.round.sticks
        last = self.number >= self.laps * 4 - 1
        stays = result.dealer_stays
        self.over = (
            self.laps == 0
            or last and not stays
            or self.rules.bankrupt and min(self.scores) < 0
            or self.rules.bankrupt and last and self.ranking()[0] == self.round.dealer
        )
        if self.over:
            self.scores[self.ranking()[0]] += self.sticks * 1000  # 沒有人拿走的立直棒歸第一名
            self.sticks = 0
            return
        self.streak = self.streak + 1 if stays or not result.wins else 0
        self.number += not stays
        self.round = self.deal()
