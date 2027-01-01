import asyncio
import random
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from mahjong.agari import Agari
from mahjong.hand_calculating.yaku_config import YakuConfig
from mahjong.shanten import Shanten

from president_bot.cogs import mahjong as cog
from president_bot.games.mahjong import computer, image
from president_bot.games.mahjong.riichi import YAKU, Riichi
from president_bot.games.mahjong.table import Discard, Game, Meld
from president_bot.games.mahjong.taiwan import Taiwan
from president_bot.games.mahjong.tiles import counts, is_complete, kind, shanten, waits
from president_bot.wallet import Wallet

HONORS = "東南西北白發中"


class Box:
    """依文字取牌，例如 123m45p東東，同一張牌不會重複拿。"""

    def __init__(self):
        self.used = set()

    def __call__(self, text):
        result, digits = [], ""
        for c in text:
            if c.isdigit():
                digits += c
                continue
            kinds = [27 + HONORS.index(c)] if c in HONORS else ["mps".index(c) * 9 + int(d) - 1 for d in digits]
            digits = ""
            for k in kinds:
                tile = next(t for t in range(k * 4, k * 4 + 4) if t not in self.used)
                self.used.add(tile)
                result.append(tile)
        return result


def put(rules, hands, melds=None, flowers=(), dealer=0, wall=None, **kwargs):
    """建立指定手牌的牌局，由莊家開始且莊家手上已多一張。沒指定的手牌放不會互相影響的空手。"""
    game = rules([rules.start_score] * 4, dealer=dealer, **kwargs)
    box = Box()
    game.hands = [box(hands.get(s, "")) for s in range(4)]
    game.melds = [[Meld(t, sorted(box(x)), 0) for t, x in (melds or {}).get(s, [])] for s in range(4)]
    game.flowers = [list(flowers) if s == 0 else [] for s in range(4)]
    if wall:
        game.wall[: len(wall)] = wall
    game.rivers = [[Discard(135)] for _ in range(4)]  # 避免被當成天胡、地胡
    game.turn, game.drawn = dealer, game.hands[dealer][-1] if game.hands[dealer] else None
    if rules is Riichi:
        game.indicators = [132] * 5  # 指示牌是中，寶牌是白
        game.hidden = [132] * 5
    return game


# ---------- 牌型 ----------
def test_shapes_match_library():
    """以成熟套件為對照，檢查胡牌與向聽數。"""
    rng, library, complete = random.Random(1), Shanten(), 0
    for i in range(3000):
        size = rng.choice((13, 14))
        # 只用部分種類的牌，才有足夠多接近胡牌的手牌
        pool = [t for t in range(136) if kind(t) in range(9 if i % 3 == 0 else 14)] if i % 3 < 2 else range(136)
        hand = counts(kind(t) for t in rng.sample(pool, size))
        assert shanten(hand, 4, True) == library.calculate_shanten(hand), hand
        if size == 14:
            complete += is_complete(hand, True)
            assert is_complete(hand, True) == Agari.is_agari(hand)
    assert complete > 20


def test_special_shapes():
    box = lambda text: counts(map(kind, Box()(text)))
    assert is_complete(box("1122m3344p5566s東東"), True) and not is_complete(box("1122m3344p5566s東東"), False)
    assert waits(box("19m19p19s東南西北白發中"), True) == (0, 8, 9, 17, 18, 26, 27, 28, 29, 30, 31, 32, 33)
    assert waits(box("1112345678999m"), True) == tuple(range(9))
    assert waits(box("123456789m123p4445s"), False) == (20, 22, 23)


# ---------- 台灣麻將 ----------
def tai(hand, won, source=None, melds=None, flowers=(), **kwargs):
    game = put(Taiwan, {0: hand + (won if source is None else "")}, {0: melds or []}, flowers, dealer=kwargs.pop("dealer", 1), **kwargs)
    tile = next(t for t in range(136) if kind(t) == kind(Box()(won)[0]) and (t in game.hands[0]) == (source is None))
    if source is None:
        game.drawn = tile
    return dict(game.tai(0, tile, source)), game.score(0, tile, source)


@pytest.mark.parametrize("hand,won,source,melds,expected", [
    ("123456789m234p567s2s", "2s", 2, None, {"門清": 1, "獨聽": 1}),
    ("123456789m234p55s67s", "8s", 2, None, {"門清": 1, "平胡": 2}),
    ("123456789m234p55s67s", "8s", None, None, {"門清自摸": 3}),
    ("2s", "2s", 2, [("chi", "123m"), ("chi", "456m"), ("pon", "東東東"), ("pon", "中中中"), ("pon", "999p")],
     {"全求": 2, "圈風（東）": 1, "三元牌（中）": 1}),
    ("2s", "2s", None, [("chi", "123m"), ("chi", "456m"), ("chi", "789m"), ("pon", "111p"), ("pon", "999p")], {"自摸": 1, "半求": 1}),
    ("123456789m11122m東東", "東", 2, None, {"門清": 1, "混一色": 4, "圈風（東）": 1}),
])
def test_tai(hand, won, source, melds, expected):
    assert tai(hand, won, source, melds)[0] == expected


def test_big_tai():
    assert tai("東東東南南南西西西北北北白白白中", "中", 2)[0] == {"門清": 1, "獨聽": 1, "字一色": 16, "五暗刻": 8, "大四喜": 16, "三元牌（白）": 1}
    # 胡別人的牌湊成的刻子不算暗刻
    assert tai("111m222m333p444s55s66s", "5s", 2)[0] == {"門清": 1, "碰碰胡": 4, "四暗刻": 5}
    assert tai("111m222m333p444s55s66s", "5s")[0] == {"門清自摸": 3, "碰碰胡": 4, "五暗刻": 8}
    assert tai("白白白發發發中123m456m789p", "中", 2)[0] == {"門清": 1, "獨聽": 1, "小三元": 4}


def test_flowers():
    hand, won = "123456789m234p55s67s", "8s"
    assert tai(hand, won, 2, flowers=[139])[0] == {"門清": 1, "正花（冬）": 1}  # 座位 0 是北家
    assert tai(hand, won, 2, flowers=[136, 137, 138, 139, 140])[0] == {"門清": 1, "花槓（春夏秋冬）": 2}
    assert tai(hand, won, 2, flowers=range(136, 144))[0] == {"門清": 1, "八仙過海": 8}


def test_taiwan_payments():
    hand, won = "123456789m234p55s67s", "8s"
    assert tai(hand, won, 2)[1].deltas == [600, 0, -600, 0]  # 底 300 加 3 台
    assert tai(hand, won, 1, streak=2)[1].deltas == [1100, -1100, 0, 0]  # 莊家放槍，莊家連 2 拉 2 加 5 台
    assert tai(hand, won)[1].deltas == [1900, -700, -600, -600]
    assert tai(hand, won, dealer=0)[1].deltas == [2100, -700, -700, -700]


def test_flower_is_replaced():
    wall = [*range(135)]
    wall.insert(0, 136)
    wall += [t for t in range(144) if t not in wall]
    game = Taiwan([0] * 4, wall=wall)
    assert game.flowers[0][0] == 136 and all(t < 136 for h in game.hands for t in h)
    assert [len(h) for h in game.hands] == [17, 16, 16, 16]


# ---------- 日本麻將 ----------
def test_every_yaku_is_translated():
    unused = {
        "Open Riichi", "Double Open Riichi", "Nagashi Mangan", "Renhou", "Daisharin", "Daichisei", "Renhou (yakuman)", "Sashikomi",
        "Paarenchan", "Aka Dora",
    }
    names = {y.name for y in vars(YakuConfig()).values() if hasattr(y, "han_closed")}
    assert names - unused == set(YAKU)


def test_riichi_scores():
    game = put(Riichi, {0: "234m345p456s66678p", 1: ""})
    # 莊家 門前清自摸和、平和、斷么九，每家付 1,300
    win = game.score(0, game.drawn, None)
    assert win.title == "3 翻 20 符" and win.deltas == [3900, -1300, -1300, -1300]
    # 子家 立直、平和、斷么九，放槍 3,900
    game = put(Riichi, {1: "234m345p456s66s78p", 0: "6p1m"})
    game.riichi[1] = 1
    win = game.score(1, game.hands[0][0], 0)
    assert win.title == "3 翻 30 符" and win.deltas == [-3900, 3900, 0, 0]
    assert win.lines == ["立直 1 翻", "平和 1 翻", "斷么九 1 翻"]


def test_no_yaku_cannot_win():
    game = put(Riichi, {0: "9p東", 1: "456s78p99m"}, {1: [("chi", "123m"), ("pon", "222p")]})
    game.discard(0, 17, False)
    assert ("win",) not in game.options.get(1, [])


def start(hands, tile, melds=None, **kwargs):
    game = put(Riichi, hands, melds, **kwargs)
    game.discard(0, kind(Box()(tile)[0]), False)
    return game


def test_priority_win_over_pon_over_chi():
    hands = {0: "5p東", 1: "46p11119999s1m", 2: "55p1199m東東南南西西1m", 3: "234m234s678s22p46p"}
    game = start(hands, "5p")
    assert ("chi", 12) in game.options[1] and ("pon",) in game.options[2] and ("win",) in game.options[3]
    game.act(1, ("chi", 12))
    game.act(2, ("pon",))
    assert game.result is None and game.waiting() == [3]  # 還有人可能胡，必須等
    game.act(3, ("pass",))
    assert game.turn == 2 and game.melds[2][0].type == "pon" and game.rivers[0][-1].called
    assert game.missed[3]  # 放過就是同巡振聽


def test_cannot_swap_called_tile():
    game = start({0: "4p東", 1: "56p7p4p1122m3344s9s", 2: "", 3: ""}, "4p")
    game.act(1, ("chi", 12))
    assert not {("discard", 12), ("discard", 15)} & set(game.options[1]) and ("discard", 0) in game.options[1]


def test_double_win_and_sticks():
    hands = {0: "5p東", 1: "234m234s678s22p46p", 2: "345m345s666s88p46p"}
    game = start(hands, "5p", streak=1, sticks=2)
    game.act(2, ("win",))
    assert game.result is None
    game.act(1, ("win",))
    first, second = game.result.wins
    assert (first.seat, second.seat) == (1, 2)
    # 本場費 300 與立直棒 2,000 只給第一位
    assert first.deltas == [-1600, 3600, 0, 0]
    assert second.deltas[2] == -second.deltas[0] and sum(game.result.deltas) == 2000 and game.sticks == 0


def test_riichi_deposit_and_furiten():
    game = put(Riichi, {0: "234m345p456s66s78p東", 1: "1m", 2: "1m", 3: "1m"})
    game.ask({0: game.turn_options(0)})
    assert ("riichi", 27) in game.options[0] and ("riichi", 1) not in game.options[0]
    game.act(0, ("riichi", 27))
    assert game.riichi[0] == 1 and game.scores[0] == 24_000 and game.sticks == 1
    assert game.waits(0) == (14, 17) and not game.furiten(0)
    game.rivers[0].append(Discard(14 * 4))
    assert game.furiten(0) and not game.may_win_on(0)


def test_robbing_a_kan():
    game = put(Riichi, {0: "5p東", 1: "234m234s678s22p46p"}, {0: [("pon", "555p")]})
    game.ask({0: game.turn_options(0)})
    game.act(0, ("kan", 13))
    assert ("win",) in game.options[1]
    game.act(1, ("win",))
    assert "搶槓 1 翻" in game.result.wins[0].lines
    other = put(Riichi, {0: "5p東", 1: "1m"}, {0: [("pon", "555p")]})
    other.ask({0: other.turn_options(0)})
    other.act(0, ("kan", 13))
    assert other.turn == 0 and other.replaced and other.shown == 2 and len(other.rinshan) == 3


def test_exhausted_payments():
    game = put(Riichi, {0: "234m345p456s66s78p", 1: "14m", 2: "14m", 3: "14m"})
    result = game.exhausted()
    assert result.deltas == [3000, -1000, -1000, -1000] and result.dealer_stays


def test_game_length_and_dealer():
    def end(game, stays, wins=True):
        game.round.result = SimpleNamespace(dealer_stays=stays, wins=[1] if wins else [])
        game.advance()

    game = Game(Riichi, 1)
    end(game, True)
    assert (game.number, game.streak) == (0, 1)
    end(game, False, wins=False)
    assert (game.number, game.streak, game.round.dealer) == (1, 2, 1)
    end(game, False), end(game, False)
    assert game.streak == 0 and not game.over
    game.scores[:] = [20_000, 20_000, 20_000, 40_000]
    end(game, True)  # 最後一局莊家連莊且第一名
    assert game.over
    broke = Game(Riichi, 2)
    broke.scores[2] = -100
    end(broke, False)
    assert broke.over
    single = Game(Taiwan, 0)
    end(single, True)
    assert single.over


@pytest.mark.parametrize("rules", [Taiwan, Riichi])
def test_full_games_keep_tiles_and_points(rules):
    rng = random.Random(5)
    for _ in range(4):
        game = Game(rules, 1)
        while not game.over:
            r = game.round
            while not r.result:
                seat = r.waiting()[0]
                with pytest.raises(ValueError):
                    r.act(seat, ("nonsense",))
                r.act(seat, computer.choose(r, seat) if rng.random() < 0.85 else rng.choice(r.options[seat]))
                tiles = [t for h in r.hands for t in h] + [t for ms in r.melds for m in ms for t in m.tiles] + r.wall
                tiles += [d.tile for river in r.rivers for d in river if not d.called] + [t for f in r.flowers for t in f]
                tiles += r.rinshan + r.indicators + r.hidden if rules is Riichi else []
                # 日本麻將每次槓，會從牌牆尾端移一張到王牌
                assert len(tiles) == len(set(tiles)) == (136 - (4 - len(r.rinshan)) if rules is Riichi else 144)
            game.advance()
            assert sum(game.scores) + game.sticks * 1000 == 4 * rules.start_score


# ---------- Discord ----------
def click(user):
    it = SimpleNamespace(guild_id=1, channel_id=7, user=SimpleNamespace(id=user), response=AsyncMock(), client=MagicMock())
    it.original_response = AsyncMock(return_value=SimpleNamespace(id=5))
    it.edit_original_response, it.is_expired = AsyncMock(), lambda: False
    it.client.get_partial_messageable.return_value.get_partial_message.return_value.edit = AsyncMock()
    return it


@pytest.fixture
def records():
    w = Wallet(":memory:")
    yield cog.Records(w)
    w.close()


@pytest.fixture(autouse=True)
def quick(monkeypatch):
    for key, value in (("AUTO_SECONDS", 0), ("RESULT_SECONDS", 0), ("TURN_SECONDS", 2)):
        monkeypatch.setattr(cog.MahjongTable, key, value)


@pytest.mark.parametrize("rules", [Taiwan, Riichi])
def test_four_people_play_through_panels(records, rules):
    async def run():
        table = cog.MahjongTable(records, click(1), rules, 0)
        task = asyncio.create_task(table.run())
        async with asyncio.timeout(20):
            while not table.message:
                await asyncio.sleep(0)
            for user in (2, 3, 4):
                await table.press_join(click(user))
            while not table.game:
                await asyncio.sleep(0)
            stranger = click(99)
            await table.press_hand(stranger)
            assert "files" not in stranger.response.send_message.await_args.kwargs
            for user in (1, 2, 3, 4):
                await table.press_hand(click(user))
            while not task.done():
                for seat, panel in table.panels.items():
                    if not table.round.result and seat in table.round.waiting():
                        assert len(panel.children) <= 25
                        await panel.act(click(seat + 1), computer.choose(table.round, seat), table.round.step)
                await asyncio.sleep(0)
            await task
        assert table.over and not table.abandoned
        assert all(p.is_finished() for p in table.panels.values())
        last = table.message.edit.await_args.kwargs["embed"]
        assert "整場結束" in last.description and len(last.description) < 4096

    asyncio.run(run())
    assert sum(records.of(1, u)[0][1] for u in (1, 2, 3, 4)) == 1


def test_stale_button_does_nothing(records):
    async def run():
        table = cog.MahjongTable(records, click(1), Taiwan, 0)
        table.players, table.game = [1, 2, 3, 4], Game(Taiwan, 0)
        panel, it = cog.HandPanel(table, 0, click(1)), click(1)
        before = table.round.step
        await panel.act(it, ("discard", table.round.kinds(0)[0]), before - 1)
        assert table.round.step == before and "已經改變" in it.response.edit_message.await_args.kwargs["content"]

    asyncio.run(run())


def test_abandoned_game_with_computers_stops(records, monkeypatch):
    monkeypatch.setattr(cog.MahjongTable, "TURN_SECONDS", 0.001)

    async def run():
        table = cog.MahjongTable(records, click(1), Taiwan, 2)
        table.started = True
        await asyncio.wait_for(table.run(), 20)
        assert table.abandoned and table.players[1:] == [None] * 3

    asyncio.run(run())
    assert records.of(1, 1) == []


def test_images():
    for rules in (Taiwan, Riichi):
        game = put(rules, {0: "123m東"}, {0: [("closed", "5555p")]}, flowers=[136])
        assert image.draw_hand(game, 0)[:4] == image.draw_table(game)[:4] == b"\x89PNG"
