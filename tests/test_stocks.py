import asyncio
from datetime import datetime
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, MagicMock

import pytest

from president_bot import stock_market as sm
from president_bot.cogs import stocks
from president_bot.sentiment import to_kind
from president_bot.wallet import STARTING_BALANCE as START
from president_bot.wallet import TAIPEI, Wallet

NONE = []
GOOD, BAD = [["positive"]] * 5, [["negative"]] * 5


def at(day, hour, minute=0):
    return datetime(2027, 1, day, hour, minute, tzinfo=TAIPEI)


@pytest.fixture
def market():
    w = Wallet(":memory:")
    m = sm.StockMarket(w)
    m.list_stock(1, 50, 60, 10_000, at(4, 12))
    yield m
    w.close()


def test_hours_and_trading_day():
    assert [sm.is_open(at(4, *t)) for t in ((11, 59), (12, 0), (23, 59), (0, 0), (9, 0))] == [False, True, True, False, False]
    assert sm.trading_day(at(5, 11, 59)) == sm.trading_day(at(4, 12)) == "2027-01-04"


def test_scores():
    good, bad, none = ["positive"], ["negative"], ["neutral"]
    assert sm.sentiment_score([]) == sm.sentiment_score([good * 5]) == 0  # 一個人洗頻道沒有用
    assert [sm.sentiment_score([good] * n) for n in (2, 3, 4, 5, 9)] == [0.25, 0.5, 0.75, 1, 1]
    assert sm.sentiment_score([good * 5, bad, bad, none, none]) == pytest.approx(-0.2)  # 每個人只算一份
    assert sm.sentiment_score([good + bad, none, none, none, none]) == 0
    assert [sm.voice_score(*v) for v in ((0, 0), (7, 0), (14, 0), (30, 5))] == [-1, 0, 1, 1]
    assert sm.voice_score(3, 3) < 0 < sm.voice_score(7, 1)


def test_daily_limit_and_new_day_base(market):
    good = GOOD
    for i in range(20):
        s = market.update(50, at(4, 13, i), good, 7, 0, noise=0.01)
    assert s.price == 15_000 and s.base == 10_000
    assert market.update(50, at(5, 0, 0), NONE, 7, 0, noise=-0.01).base == 10_000  # 收市前最後一期仍屬前一日
    s = market.update(50, at(5, 12, 10), good, 7, 0, noise=0.01)
    assert s.base == 14_850 and s.price > 15_000
    for i in range(40):
        s = market.update(50, at(5, 13, i), BAD, 0, 0, noise=-0.01)
    assert s.price == 7_425


def test_min_price():
    assert sm.next_price(100, 100, -1, -1, -0.01) == 100


def test_trade(market):
    now = at(4, 12)
    market.db.execute("UPDATE stocks SET price = 3333")
    assert market.buy(1, 2, 50, 3, now) == (105, 5)  # 99.99 進位成 100，再加 5% 手續費
    assert market.wallet.balance(1, 2) == START - 105
    with pytest.raises(sm.MarketError, match="持股不足"):
        market.sell(1, 2, 50, 4, now)
    with pytest.raises(sm.MarketError, match="休市"):
        market.sell(1, 2, 50, 1, at(5, 6))
    assert market.sell(1, 2, 50, 3, now) == (99, -6)
    assert market.holdings(1, 2) == []


def test_delist_pays_owners(market):
    market.buy(1, 2, 50, 5, at(4, 12))
    assert market.delist(50) == 1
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
        cog = stocks.Stocks(bot, model)
        cog.slot = cog.slot_of(at(4, 12, 0))
        say = lambda user, text, **k: NS(channel=NS(id=k.get("ch", 50)), author=NS(id=user, bot=k.get("bot", False)), created_at=at(4, k.get("h", 12)), content=text)
        for m in (say(1, "讚"), say(2, "好"), say(3, "機器人", bot=True), say(4, "別的頻道", ch=51), say(5, "休市", h=6)):
            await cog.on_message(m)
        await cog.step(at(4, 12, 1))
        assert not model.classify.called
        await cog.step(at(4, 12, 10))
        model.classify.assert_called_once_with(["讚", "好"])
        row = market.history(50)[-1]
        assert row[0] == int(at(4, 12, 10).timestamp()) and row[2:] == (2, 0, 0, 2, 1.0, 1.0)
        # 休市期間不更新
        cog.slot = cog.slot_of(at(5, 5, 0))
        await cog.step(at(5, 5, 10))
        assert len(market.history(50)) == 1

        for command, args in ((cog.show_all, ()), (cog.trend, (NS(id=50, name="閒聊"),)), (cog.portfolio, ())):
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
    assert market.add_plan(1, 2, 50, 250, 1, at(4, 12)) == "2027-01-05"
    assert market.run_plans(at(4, 13)) == [] == market.run_plans(at(5, 11, 59))
    notice, = market.run_plans(at(5, 12))
    assert notice.user_id == 2 and "**2** 股" in notice.text
    assert market.wallet.balance(1, 2) == START - 210 and market.run_plans(at(5, 20)) == []
    assert market.run_plans(at(6, 4)) == []  # 休市
    assert len(market.run_plans(at(9, 12))) == 1 and market.orders(1, 2)[0].next_day == "2027-01-10"  # 錯過的不補


def test_plan_skips_and_replaces(market):
    market.add_plan(1, 2, 50, 50, 1, at(4, 12))
    market.add_plan(1, 2, 50, 5_000, 7, at(4, 12))
    assert len(market.orders(1, 2)) == 1
    notice, = market.run_plans(at(5, 12))
    assert "餘額不足" in notice.text and market.wallet.balance(1, 2) == START and market.holdings(1, 2) == []
    assert market.orders(1, 2)[0].next_day == "2027-01-12"
    market.add_plan(1, 2, 50, 104, 1, at(5, 12))
    assert "不夠買 1 股" in market.run_plans(at(6, 12))[0].text


def test_targets(market):
    with pytest.raises(sm.MarketError, match="持股不足"):
        market.add_target(1, 2, 50, 12_000, None)
    market.buy(1, 2, 50, 5, at(4, 12))  # 花 525
    with pytest.raises(sm.MarketError, match="相同"):
        market.add_target(1, 2, 50, 10_000, None)
    assert market.add_target(1, 2, 50, 12_000, 2) and not market.add_target(1, 2, 50, 9_000, None)
    for price in (11_999, 9_001):
        set_price(market, price)
        assert market.run_targets(50) == []
    set_price(market, 12_500)
    notice, = market.run_targets(50)
    assert "停利" in notice.text and "**250** 元（損益 +40）" in notice.text and market.run_targets(50) == []
    set_price(market, 8_000)
    assert "停損賣出 **3** 股" in market.run_targets(50)[0].text
    assert market.holdings(1, 2) == [] == market.orders(1, 2) and market.wallet.balance(1, 2) == START - 525 + 250 + 240


def test_target_without_shares_and_cancel(market):
    market.buy(1, 2, 50, 1, at(4, 12))
    market.add_target(1, 2, 50, 12_000, None), market.add_target(1, 2, 50, 9_000, None)
    first, second = market.orders(1, 2)
    with pytest.raises(sm.MarketError, match="沒有這筆"):
        market.cancel(1, 3, first.id)  # 不能取消別人的
    market.cancel(1, 2, second.id)
    market.sell(1, 2, 50, 1, at(4, 12))
    set_price(market, 13_000)
    assert "沒有持股" in market.run_targets(50)[0].text and market.orders(1, 2) == []
    market.add_plan(1, 2, 50, 100, 1, at(4, 12))
    market.delist(50)
    assert market.orders(1, 2) == []


def test_step_runs_orders_and_sends_dm(market):
    async def run():
        model = MagicMock()
        model.classify.side_effect = lambda texts: ["positive"] * len(texts)
        user = NS(send=AsyncMock())
        bot = MagicMock(wallet=market.wallet)
        bot.get_user.return_value = user
        bot.get_channel.return_value.members = []
        cog = stocks.Stocks(bot, model)
        cog.slot = cog.slot_of(at(5, 11, 59))
        market.add_plan(1, 2, 50, 250, 1, at(4, 12))
        await cog.step(at(5, 12, 0))
        assert "定期定額買進" in user.send.await_args.args[0]
        market.add_target(1, 2, 50, 10_100, None)
        cog.slot = cog.slot_of(at(5, 23, 50))  # 收市前最後一次更新也要成交
        for i in range(5):  # 五個人都說一樣的話，仍算五個人
            await cog.on_message(NS(channel=NS(id=50), author=NS(id=i, bot=False), created_at=at(5, 23, 52), content="讚"))
        await cog.step(at(6, 0, 0))
        assert "停利賣出" in user.send.await_args.args[0] and user.send.await_count == 2
        for command, args in ((cog.plan, (NS(id=50, mention=""), 100)), (cog.show_orders, ()), (cog.cancel_order, (3,))):
            it = NS(guild_id=1, user=NS(id=2), response=AsyncMock())
            await command.callback(cog, it, *args)
            it.response.send_message.assert_awaited_once()

    asyncio.run(run())


def test_buy_targets(market):
    assert not market.add_target(1, 2, 50, 9_000, 3, buying=True) and market.add_target(1, 3, 50, 11_000, 99, buying=True)
    assert market.wallet.balance(1, 2) == START and market.run_targets(50) == []
    set_price(market, 8_900)
    notice, = market.run_targets(50)
    assert "到價買進 **3** 股" in notice.text and market.wallet.balance(1, 2) == START - 281  # 267 加手續費 14
    set_price(market, 11_000)
    assert "餘額不足" in market.run_targets(50)[0].text
    assert market.orders(1, 3) == [] == market.holdings(1, 3) and market.wallet.balance(1, 3) == START


@pytest.mark.parametrize("side,leverage,price,profit", [(1, 5, 11_000, 250), (1, 2, 9_000, -100), (-1, 3, 9_000, 150), (-1, 1, 11_000, -50)])
def test_position_profit(market, side, leverage, price, profit):
    now = at(4, 12)
    position, fee = market.open_position(1, 2, 50, side, 500, leverage, now)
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
    position, _ = market.open_position(1, 2, 50, side, 500, leverage, at(4, 12))
    line = position.liquidation_price
    set_price(market, line + side * 20)
    assert market.run_liquidations(50) == []
    set_price(market, line - side)
    notice, = market.run_liquidations(50)
    assert notice.user_id == 2 and "強制平倉" in notice.text and market.positions(1, 2) == []
    assert 95 <= market.wallet.balance(1, 2) - (START - 525) <= 100


def test_loss_never_exceeds_margin_and_limits(market, monkeypatch):
    market.open_position(1, 2, 50, -1, 500, 5, at(4, 12))
    set_price(market, 20_000)
    assert "拿回 **0** 元（損益 -500）" in market.run_liquidations(50)[0].text
    assert market.wallet.balance(1, 2) == START - 525
    monkeypatch.setattr(sm, "MAX_MARGIN", 300)
    market.open_position(1, 2, 50, 1, 200, 1, at(4, 12))
    with pytest.raises(sm.MarketError, match="還能投入 100"):
        market.open_position(1, 2, 50, 1, 101, 1, at(4, 12))
    set_price(market, 30_000)
    market.delist(50)
    assert market.positions(1, 2) == [] and market.wallet.balance(1, 2) == START - 525 - 210 + 300


def test_position_commands(market):
    async def run():
        cog = stocks.Stocks(MagicMock(wallet=market.wallet), MagicMock())
        market.list_stock(1, 50, None, 1, at(4, 12))
        channel, texts = NS(id=50, mention="<#50>"), []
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
    assert market.add_plan(1, 2, 50, 250, 1, at(5, 10)) == "2027-01-05"
    assert market.run_plans(at(5, 11, 59)) == [] and len(market.run_plans(at(5, 12))) == 1
