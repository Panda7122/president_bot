import asyncio
from datetime import datetime
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, MagicMock

import pytest

from president_bot import stock_list as sl
from president_bot import stock_market as sm
from president_bot.cogs import stocks
from president_bot.sentiment import to_kind
from president_bot.wallet import STARTING_BALANCE as START
from president_bot.catalog import CatalogError
from president_bot.wallet import TAIPEI, GameResult, Wallet

RULES = {
    sl.CHAT: {"sentiment": 5, "chatters": 5, "voice_impact": 0.1, "voice_people": 7, "noise": 1, "leverage": 5},
    sl.CASINO: {"profit": 3, "full_profit": 10_000, "activity": 0.2, "players": 3, "noise": 0.5, "leverage": 1},
}
CHAT = sl.StockEntry("a", "閒聊", "💬", sl.CHAT, "閒聊", "語音", frozenset(), 100, RULES[sl.CHAT])
SLOTS = sl.StockEntry("s", "拉霸", "🎰", sl.CASINO, "77", "", frozenset({"🎰 拉霸"}), 100, RULES[sl.CASINO], "代幣不能換錢")
GOOD, BAD = [["positive"]] * 5, [["negative"]] * 5


def talk(chat, people=7, streams=0):
    return sm.ChatReport(chat, people, streams)


def at(day, hour, minute=0):
    return datetime(2027, 1, day, hour, minute, tzinfo=TAIPEI)


@pytest.fixture
def market():
    w = Wallet(":memory:")
    m = sm.StockMarket(w)
    m.list_stock(CHAT, 1, at(4, 12))
    yield m
    w.close()


def test_hours_and_trading_day():
    assert [sm.is_open(at(4, *t)) for t in ((11, 59), (12, 0), (23, 59), (0, 0), (9, 0))] == [False, True, True, False, False]
    assert sm.trading_day(at(5, 11, 59)) == sm.trading_day(at(4, 12)) == "2027-01-04"


def test_scores():
    good, bad, none = ["positive"], ["negative"], ["neutral"]
    assert sm.sentiment_score([], 5) == sm.sentiment_score([good * 5], 5) == 0  # 一個人洗頻道沒有用
    assert [sm.sentiment_score([good] * n, 5) for n in (2, 3, 4, 5, 9)] == [0.25, 0.5, 0.75, 1, 1]
    assert sm.sentiment_score([good * 5, bad, bad, none, none], 5) == pytest.approx(-0.2)  # 每個人只算一份
    assert sm.sentiment_score([good + bad, none, none, none, none], 5) == 0
    assert [sm.crowd_score(*v) for v in ((0, 7), (7, 7), (14, 7), (30, 7, 10))] == [-1, 0, 1, 1]
    assert sm.crowd_score(3, 7, 6) < 0 < sm.crowd_score(7, 7, 2)


def test_daily_limit_and_new_day_base(market):
    good = GOOD
    for i in range(20):
        s = market.update("a", at(4, 13, i), talk(good), noise=1)
    assert s.price == 15_000 and s.base == 10_000
    assert market.update("a", at(5, 0, 0), talk([]), noise=-1).base == 10_000  # 收市前最後一期仍屬前一日
    s = market.update("a", at(5, 12, 10), talk(good), noise=1)
    assert s.base == 14_850 and s.price > 15_000
    for i in range(40):
        s = market.update("a", at(5, 13, i), talk(BAD, 0), noise=-1)
    assert s.price == 7_425


def test_min_price():
    assert sm.next_price(100, 100, -0.06) == 100


def test_trade(market):
    now = at(4, 12)
    market.db.execute("UPDATE stocks SET price = 3333")
    assert market.buy(1, 2, "a", 3, now) == (105, 5)  # 99.99 進位成 100，再加 5% 手續費
    assert market.wallet.balance(1, 2) == START - 105
    with pytest.raises(sm.MarketError, match="持股不足"):
        market.sell(1, 2, "a", 4, now)
    with pytest.raises(sm.MarketError, match="休市"):
        market.sell(1, 2, "a", 1, at(5, 6))
    assert market.sell(1, 2, "a", 3, now) == (99, -6)
    assert market.holdings(1, 2) == []


def test_delist_pays_owners(market):
    market.buy(1, 2, "a", 5, at(4, 12))
    with pytest.raises(sm.MarketError, match="還在"):
        market.delist("a")
    market.live.clear()  # 從清單移除後重新啟動
    with pytest.raises(sm.MarketError, match="暫停交易"):
        market.sell(1, 2, "a", 1, at(4, 12))
    assert market.delist("a") == 1
    assert market.wallet.balance(1, 2) == START - 25 and market.all() == []


def test_message_box_limits():
    box = sm.MessageBox()
    for text in ("a", "a ", "b", "c", "d", "e", "f", "  "):
        box.add(1, text)
    box.add(2, "a")
    assert box.users == {1: ["a", "b", "c", "d", "e"], 2: ["a"]}


def test_kinds():
    assert [to_kind(*a) for a in (("positive", 0.9), ("NEGATIVE", 0.9), ("negative", 0.5), ("neutral", 0.9))] == [
        "positive", "negative", "neutral", "neutral",
    ]


def member(bot=False, stream=False, **state):
    base = dict(self_mute=False, mute=False, self_deaf=False, deaf=False)
    return NS(bot=bot, voice=NS(**{**base, **state}, self_stream=stream))


def test_step_collects_and_updates(market):
    async def run():
        model = MagicMock()
        model.classify.side_effect = lambda texts: ["positive"] * len(texts)
        bot = MagicMock(wallet=market.wallet)
        bot.get_channel.return_value.members = [
            member(), member(self_mute=True, stream=True), member(deaf=True), member(bot=True),
        ]
        cog = stocks.Stocks(bot, model, {})
        cog.market = market
        cog.listings["a"] = stocks.Listing(CHAT, 50, 60)
        cog.slot = cog.slot_of(at(4, 12, 0))
        say = lambda user, text, **k: NS(channel=NS(id=k.get("ch", 50)), author=NS(id=user, bot=k.get("bot", False)), created_at=at(4, k.get("h", 12)), content=text)
        for m in (say(1, "讚"), say(2, "好"), say(3, "機器人", bot=True), say(4, "別的頻道", ch=51), say(5, "休市", h=6)):
            await cog.on_message(m)
        await cog.step(at(4, 12, 1))
        assert not model.classify.called
        await cog.step(at(4, 12, 10))
        model.classify.assert_called_once_with(["讚", "好"])
        row = market.history("a")[-1]
        assert row[0] == int(at(4, 12, 10).timestamp()) and tuple(row[2].values()) == (2, 0, 0, 2, 1.0, 1.0)
        # 休市期間不更新
        cog.slot = cog.slot_of(at(5, 5, 0))
        await cog.step(at(5, 5, 10))
        assert len(market.history("a")) == 1

        for command, args in ((cog.show_all, ()), (cog.trend, ("閒聊",)), (cog.portfolio, ())):
            it = NS(guild_id=1, user=NS(id=2), response=AsyncMock())
            await command.callback(cog, it, *args)
            it.response.send_message.assert_awaited_once()

    asyncio.run(run())


def set_price(market, cents):
    market.db.execute("UPDATE stocks SET price = ?", (cents,))


@pytest.mark.parametrize("price", [100, 333, 9_999, 10_000, 1_234_567])
def test_affordable_is_the_maximum(price):
    def total(n):
        cost = -(-price * n // 100)
        return cost + sm.fee_for(cost)

    for budget in (1, 2, 104, 105, 999, 12_345, 10_000_000):
        n = sm.affordable(price, budget)
        assert total(n) <= budget < total(n + 1) or n == 0 and budget < total(1)


def test_plan_buys_once_per_day(market):
    assert market.add_plan(1, 2, "a", 250, 1, at(4, 12)) == "2027-01-05"
    assert market.run_plans(at(4, 13)) == [] == market.run_plans(at(5, 11, 59))
    notice, = market.run_plans(at(5, 12))
    assert notice.user_id == 2 and "**2** 股" in notice.text
    assert market.wallet.balance(1, 2) == START - 210 and market.run_plans(at(5, 20)) == []
    assert market.run_plans(at(6, 4)) == []  # 休市
    assert len(market.run_plans(at(9, 12))) == 1 and market.orders(1, 2)[0].next_day == "2027-01-10"  # 錯過的不補


def test_plan_skips_and_replaces(market):
    market.add_plan(1, 2, "a", 50, 1, at(4, 12))
    market.add_plan(1, 2, "a", 5_000, 7, at(4, 12))
    assert len(market.orders(1, 2)) == 1
    notice, = market.run_plans(at(5, 12))
    assert "餘額不足" in notice.text and market.wallet.balance(1, 2) == START and market.holdings(1, 2) == []
    assert market.orders(1, 2)[0].next_day == "2027-01-12"
    market.add_plan(1, 2, "a", 104, 1, at(5, 12))
    assert "不夠買 1 股" in market.run_plans(at(6, 12))[0].text


def test_targets(market):
    with pytest.raises(sm.MarketError, match="持股不足"):
        market.add_target(1, 2, "a", 12_000, None)
    market.buy(1, 2, "a", 5, at(4, 12))  # 花 525
    with pytest.raises(sm.MarketError, match="相同"):
        market.add_target(1, 2, "a", 10_000, None)
    assert market.add_target(1, 2, "a", 12_000, 2) and not market.add_target(1, 2, "a", 9_000, None)
    for price in (11_999, 9_001):
        set_price(market, price)
        assert market.run_targets("a") == []
    set_price(market, 12_500)
    notice, = market.run_targets("a")
    assert "停利" in notice.text and "**250** 元（損益 +40）" in notice.text and market.run_targets("a") == []
    set_price(market, 8_000)
    assert "停損賣出 **3** 股" in market.run_targets("a")[0].text
    assert market.holdings(1, 2) == [] == market.orders(1, 2) and market.wallet.balance(1, 2) == START - 525 + 250 + 240


def test_target_without_shares_and_cancel(market):
    market.buy(1, 2, "a", 1, at(4, 12))
    market.add_target(1, 2, "a", 12_000, None), market.add_target(1, 2, "a", 9_000, None)
    first, second = market.orders(1, 2)
    with pytest.raises(sm.MarketError, match="沒有這筆"):
        market.cancel(1, 3, first.id)  # 不能取消別人的
    market.cancel(1, 2, second.id)
    market.sell(1, 2, "a", 1, at(4, 12))
    set_price(market, 13_000)
    assert "沒有持股" in market.run_targets("a")[0].text and market.orders(1, 2) == []
    market.add_plan(1, 2, "a", 100, 1, at(4, 12))
    market.live.clear()
    market.delist("a")
    assert market.orders(1, 2) == []


def test_step_runs_orders_and_sends_dm(market):
    async def run():
        model = MagicMock()
        model.classify.side_effect = lambda texts: ["positive"] * len(texts)
        user = NS(send=AsyncMock())
        bot = MagicMock(wallet=market.wallet)
        bot.get_user.return_value = user
        bot.get_channel.return_value.members = []
        cog = stocks.Stocks(bot, model, {})
        cog.market = market
        cog.listings["a"] = stocks.Listing(CHAT, 50, 60)
        cog.slot = cog.slot_of(at(5, 11, 59))
        market.add_plan(1, 2, "a", 250, 1, at(4, 12))
        await cog.step(at(5, 12, 0))
        assert "定期定額買進" in user.send.await_args.args[0]
        market.add_target(1, 2, "a", 10_100, None)
        cog.slot = cog.slot_of(at(5, 23, 50))  # 收市前最後一次更新也要成交
        for i in range(5):  # 五個人都說一樣的話，仍算五個人
            await cog.on_message(NS(channel=NS(id=50), author=NS(id=i, bot=False), created_at=at(5, 23, 52), content="讚"))
        await cog.step(at(6, 0, 0))
        assert "停利賣出" in user.send.await_args.args[0] and user.send.await_count == 2
        for command, args in ((cog.plan, ("閒聊", 100)), (cog.show_orders, ()), (cog.cancel_order, (3,))):
            it = NS(guild_id=1, user=NS(id=2), response=AsyncMock())
            await command.callback(cog, it, *args)
            it.response.send_message.assert_awaited_once()

    asyncio.run(run())


def test_buy_targets(market):
    assert not market.add_target(1, 2, "a", 9_000, 3, buying=True) and market.add_target(1, 3, "a", 11_000, 99, buying=True)
    assert market.wallet.balance(1, 2) == START and market.run_targets("a") == []
    set_price(market, 8_900)
    notice, = market.run_targets("a")
    assert "到價買進 **3** 股" in notice.text and market.wallet.balance(1, 2) == START - 281  # 267 加手續費 14
    set_price(market, 11_000)
    assert "餘額不足" in market.run_targets("a")[0].text
    assert market.orders(1, 3) == [] == market.holdings(1, 3) and market.wallet.balance(1, 3) == START


@pytest.mark.parametrize("side,leverage,price,profit", [(1, 5, 11_000, 250), (1, 2, 9_000, -100), (-1, 3, 9_000, 150), (-1, 1, 11_000, -50)])
def test_position_profit(market, side, leverage, price, profit):
    now = at(4, 12)
    position, fee = market.open_position(1, 2, "a", side, 500, leverage, now)
    assert fee == 25 and market.wallet.balance(1, 2) == START - 525
    set_price(market, price)
    with pytest.raises(sm.MarketError, match="沒有這個倉位"):
        market.close_position(1, 3, position.id, now)
    with pytest.raises(sm.MarketError, match="休市"):
        market.close_position(1, 2, position.id, at(5, 6))
    assert market.close_position(1, 2, position.id, now)[1:] == (500 + profit, profit)
    assert market.wallet.balance(1, 2) == START - 25 + profit and market.positions(1, 2) == []


@pytest.mark.parametrize("side", [1, -1])
@pytest.mark.parametrize("leverage", range(1, sm.MAX_LEVERAGE + 1))
def test_liquidation(market, side, leverage):
    position, _ = market.open_position(1, 2, "a", side, 500, leverage, at(4, 12))
    line = position.liquidation_price
    set_price(market, line + side * 20)
    assert market.run_liquidations("a") == []
    set_price(market, line - side)
    notice, = market.run_liquidations("a")
    assert notice.user_id == 2 and "強制平倉" in notice.text and market.positions(1, 2) == []
    assert 95 <= market.wallet.balance(1, 2) - (START - 525) <= 100


def test_loss_never_exceeds_margin_and_limits(market, monkeypatch):
    market.open_position(1, 2, "a", -1, 500, 5, at(4, 12))
    set_price(market, 20_000)
    assert "拿回 **0** 元（損益 -500）" in market.run_liquidations("a")[0].text
    assert market.wallet.balance(1, 2) == START - 525
    monkeypatch.setattr(sm, "MAX_MARGIN", 300)
    market.open_position(1, 2, "a", 1, 200, 1, at(4, 12))
    with pytest.raises(sm.MarketError, match="還能投入 100"):
        market.open_position(1, 2, "a", 1, 101, 1, at(4, 12))
    set_price(market, 30_000)
    market.live.clear()
    market.delist("a")
    assert market.positions(1, 2) == [] and market.wallet.balance(1, 2) == START - 525 - 210 + 300


def test_position_commands(market):
    async def run():
        cog = stocks.Stocks(MagicMock(wallet=market.wallet), MagicMock(), {})
        cog.market = market
        channel, texts = "a", []
        with pytest.MonkeyPatch.context() as patch:
            patch.setattr(sm, "is_open", lambda now: True)
            for command, args in (
                (cog.long, (channel, 100, 5)), (cog.short, (channel, 100)), (cog.show_positions, ()), (cog.close_position, (1,)),
                (cog.buy_target, (channel, 90.5, 2)), (cog.show_orders, ()),
            ):
                it = NS(guild_id=1, user=NS(id=2, mention="@"), response=AsyncMock())
                await command.callback(cog, it, *args)
                call = it.response.send_message.await_args
                texts.append(call.args[0] if call.args else call.kwargs["embed"].description)
        assert "84.00" in texts[0] and "180.00" in texts[1] and "#1" in texts[2] and "#2" in texts[2]
        assert "拿回 **100** 元" in texts[3] and "跌到 90.50 元買進 2 股" in texts[5]

    asyncio.run(run())


def test_plan_before_opening_starts_today(market):
    assert market.add_plan(1, 2, "a", 250, 1, at(5, 10)) == "2027-01-05"
    assert market.run_plans(at(5, 11, 59)) == [] and len(market.run_plans(at(5, 12))) == 1


# ---------- 賭場股 ----------
def won(user, stake, payout, game="🎰 拉霸", channel=77):
    return GameResult(channel, user, game, stake, payout)


def test_casino_price_follows_players(market):
    def change(*results):
        report = sm.CasinoReport()
        for x in results:
            report.add(x)
        return report.change(SLOTS)

    assert change() == pytest.approx(-0.2)  # 沒人玩就跌
    assert change(won(1, 100, 100)) == pytest.approx(-0.2)  # 退款不算
    assert -0.2 < change(won(1, 100, 200), won(2, 100, 0)) < 0
    assert change(*(won(i, 1_000, 2_000, "🪙 擲硬幣") for i in range(3))) == pytest.approx(0.9)
    assert change(*(won(i, 1_000, 960) for i in range(3))) == pytest.approx(0)  # 剛好輸掉莊家優勢，不漲不跌
    assert change(*(won(i, 10**6, 9 * 10**6) for i in range(9))) == pytest.approx(3.2)  # 有上限
    assert change(*(won(i, 5_000, 0) for i in range(3))) == pytest.approx(-3)
    # 玩家提早知道結果，也不能穩賺：漲到底仍低於手續費
    assert (SLOTS.rules["profit"] + SLOTS.rules["activity"]) * SLOTS.rules["leverage"] < 5
    market.list_stock(SLOTS, 1, at(4, 12))
    with pytest.raises(sm.MarketError, match="最高只能開 1 倍"):
        market.open_position(1, 2, "s", 1, 100, 2, at(4, 12))


def test_bets_reach_the_right_stock(market):
    wallet = market.wallet
    other = sl.StockEntry("all", "全部", "🎲", sl.CASINO, "77", "", frozenset(), 100, SLOTS.rules)

    async def run():
        cog = stocks.Stocks(MagicMock(wallet=wallet), MagicMock(), {})
        cog.market = market
        for entry in (SLOTS, other):
            market.list_stock(entry, 1, at(4, 12))
            cog.listings[entry.id] = stocks.Listing(entry, 77)
        wallet.watchers += [MagicMock(side_effect=RuntimeError), lambda result: cog.on_result(result, at(4, 12, 5))]
        for game, channel in (("🎰 拉霸", 77), ("🎰 拉霸", 78), ("🎯 輪盤", 77), ("🦹 搶劫行動", 77), ("🎰 拉霸", None)):
            bet = wallet.place_bet(1, 2, 100, game, channel)
            assert wallet.settle(bet, 300) and not wallet.settle(bet, 300)
        assert (cog.casino["s"].bets, cog.casino["all"].bets, cog.casino["all"].profit) == (1, 2, 400)
        cog.on_result(won(5, 1, 0), at(5, 6))  # 休市
        assert cog.casino["s"].bets == 1 and wallet._channels == {}
        cog.slot = cog.slot_of(at(4, 12, 0))
        await cog.step(at(4, 12, 10))
        assert cog.casino == {} and market.history("s")[0][2] == {"players": 1, "bets": 1, "stake": 100, "profit": 200, "expected": 4}
        shown = ""
        for command, args in ((cog.trend, ("拉霸",)), (cog.show_all, ())):
            it = NS(guild_id=1, user=NS(id=2), response=AsyncMock())
            await command.callback(cog, it, *args)
            shown += it.response.send_message.await_args.kwargs["embed"].description
        text = it.response.send_message.await_args.kwargs["embed"].description
        assert "代幣不能換錢" in shown
        assert "賭場股" in text and "<#77>" in text and "暫停交易" in text  # 閒聊沒有找到頻道

    asyncio.run(run())


def test_connect_finds_channels(market, caplog):
    def make(number, name):
        return NS(id=number, name=name)

    def entry(key, channel, kind=sl.CASINO, voice=""):
        return sl.StockEntry(key, key, "📈", kind, channel, voice, frozenset(), 100, (CHAT if kind == sl.CHAT else SLOTS).rules)

    guild = NS(id=1, text_channels=[make(7, "拉霸"), make(8, "重複"), make(9, "重複")], voice_channels=[make(60, "語音")])
    guild.get_channel = lambda number: make(number, "x") if number == 77 else None
    rows = [entry("by_id", "77"), entry("by_name", "拉霸"), entry("twice", "重複"), entry("lost", "不存在"), entry("empty", ""), entry("talk", "拉霸", sl.CHAT, "語音")]
    for enabled in (False, True):
        bot = MagicMock(wallet=market.wallet, guilds=[guild], config=NS(guild_id=None, stocks_enabled=enabled, sentiment_model="x"))
        cog = stocks.Stocks(bot, MagicMock(), {e.id: e for e in rows})
        cog.connect(at(4, 12))
        assert {k: (x.channel, x.voice) for k, x in cog.listings.items()} == {"by_id": (77, None), "by_name": (7, None)} | ({"talk": (7, 60)} if enabled else {})
    assert "2 個頻道" in caplog.text and "找不到頻道「不存在」" in caplog.text and "STOCKS_ENABLED" in caplog.text


def test_stock_file_rules(tmp_path):
    for entry in sl.load_stocks().values():  # 專案內附的清單
        if entry.kind == sl.CASINO:  # 玩家提早知道結果，也不能穩賺
            assert (entry.rules["profit"] + entry.rules["activity"]) * entry.rules["leverage"] < 5
    good = "".join(f"[{kind}]\n" + "".join(f"{k} = {v}\n" for k, v in rules.items()) for kind, rules in RULES.items())
    good += '[[stocks]]\nid = "y"\nname = "拉霸娛樂"\ntype = "casino"\n'
    extra = good + '\n[[stocks]]\nid = "x"\nname = "測試"\ntype = "casino"\nchannel = "#賭場"\nprofit = 1.5\n'
    (tmp_path / sl.FILE).write_text(extra, encoding="utf-8")
    entry = sl.load_stocks(tmp_path)["x"]
    assert entry.rules == RULES[sl.CASINO] | {"profit": 1.5} and entry.channel == "賭場" and entry.counts("刮刮樂") and not entry.counts("🦹 搶劫行動")
    for bad, text in (
        (extra + 'sentiment = 1\n', "不認得 sentiment"), (extra + 'games = ["麻將"]\n', "games 只能填"), (extra + 'leverage = 9\n', "不能超過 5"),
        (extra.replace('"測試"', '"拉霸娛樂"'), "重複"), (good.replace("\nprofit = 3", ""), "profit"),
    ):
        (tmp_path / sl.FILE).write_text(bad, encoding="utf-8")
        with pytest.raises(CatalogError, match=text):
            sl.load_stocks(tmp_path)


def test_game_names_match_the_games():
    from president_bot.cogs import casino, party, tables
    source = "".join(open(m.__file__, encoding="utf-8").read() for m in (casino, party, tables))
    for name, title in sl.GAMES.items():
        assert f'"{title}"' in source or name == "刮刮樂"
