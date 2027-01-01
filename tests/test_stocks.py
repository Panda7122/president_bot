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

NONE = {"positive": 0, "negative": 0, "neutral": 0}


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
    assert [sm.is_open(at(4, *t)) for t in ((4, 59), (5, 0), (8, 59), (9, 0), (0, 0))] == [True, False, False, True, True]
    assert sm.trading_day(at(5, 4, 59)) == sm.trading_day(at(4, 9)) == "2027-01-04"


def test_scores():
    assert sm.sentiment_score(60, 20, 20) == pytest.approx(0.4)
    assert sm.sentiment_score(0, 0, 0) == 0
    assert [sm.voice_score(*v) for v in ((0, 0), (7, 0), (14, 0), (30, 5))] == [-1, 0, 1, 1]
    assert sm.voice_score(3, 3) < 0 < sm.voice_score(7, 1)


def test_daily_limit_and_new_day_base(market):
    good = {"positive": 1, "negative": 0, "neutral": 0}
    for i in range(20):
        s = market.update(50, at(4, 13, i), good, 7, 0, noise=0.01)
    assert s.price == 15_000 and s.base == 10_000
    assert market.update(50, at(5, 5, 0), NONE, 7, 0, noise=-0.01).base == 10_000  # 收市前最後一期仍屬前一日
    s = market.update(50, at(5, 9, 10), good, 7, 0, noise=0.01)
    assert s.base == 14_850 and s.price > 15_000
    for i in range(40):
        s = market.update(50, at(5, 10, i), {"positive": 0, "negative": 1, "neutral": 0}, 0, 0, noise=-0.01)
    assert s.price == 7_425


def test_min_price():
    assert sm.next_price(100, 100, -1, -1, -0.01) == 100


def test_trade(market):
    now = at(4, 12)
    market.db.execute("UPDATE stocks SET price = 3333")
    assert market.buy(1, 2, 50, 3, now) == 100  # 99.99 進位
    assert market.wallet.balance(1, 2) == START - 100
    with pytest.raises(sm.MarketError, match="持股不足"):
        market.sell(1, 2, 50, 4, now)
    with pytest.raises(sm.MarketError, match="休市"):
        market.sell(1, 2, 50, 1, at(5, 6))
    assert market.sell(1, 2, 50, 3, now) == (99, -1)
    assert market.holdings(1, 2) == []


def test_delist_pays_owners(market):
    market.buy(1, 2, 50, 5, at(4, 12))
    assert market.delist(50) == 1
    assert market.wallet.balance(1, 2) == START and market.all() == []


def test_message_box_limits():
    box = sm.MessageBox()
    for text in ("a", "a ", "b", "c", "d", "e", "f", "  "):
        box.add(1, text)
    box.add(2, "a")
    assert list(box.texts) == ["a", "b", "c", "d", "e"]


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
        model.count.return_value = {"positive": 2, "negative": 0, "neutral": 0}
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
        assert not model.count.called
        await cog.step(at(4, 12, 10))
        model.count.assert_called_once_with(["讚", "好"])
        row = market.history(50)[-1]
        assert row[0] == int(at(4, 12, 10).timestamp()) and row[2:] == (2, 0, 0, 1.0, 1.0)
        # 休市期間不更新
        cog.slot = cog.slot_of(at(5, 5, 0))
        await cog.step(at(5, 5, 10))
        assert len(market.history(50)) == 1

        for command, args in ((cog.show_all, ()), (cog.trend, (NS(id=50, name="閒聊"),)), (cog.portfolio, ())):
            it = NS(guild_id=1, user=NS(id=2), response=AsyncMock())
            await command.callback(cog, it, *args)
            it.response.send_message.assert_awaited_once()

    asyncio.run(run())
