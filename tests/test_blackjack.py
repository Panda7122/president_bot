import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from president_bot.cogs import casino
from president_bot.games import blackjack as bj
from president_bot.wallet import STARTING_BALANCE as START
from president_bot.wallet import Wallet


def cards(text):
    return [(rank, "♠") for rank in text.split()]


def click():
    return SimpleNamespace(guild_id=1, channel_id=50, user=SimpleNamespace(id=2), response=AsyncMock(), edit_original_response=AsyncMock())


@pytest.fixture
def wallet():
    w = Wallet(":memory:")
    yield w
    assert w.refund_open_bets() == 0
    w.close()


@pytest.fixture(autouse=True)
def fast(monkeypatch):
    monkeypatch.setattr(casino, "pause", AsyncMock())


@pytest.mark.parametrize("hand,points", [("A K", 21), ("A A", 12), ("A 9 5", 15), ("A A 9", 21), ("K Q 2", 22)])
def test_total(hand, points):
    assert bj.total(cards(hand)) == points


# 發牌順序：玩家、莊家、玩家、莊家，之後依序補牌
@pytest.mark.parametrize("deck,action,change", [
    ("A 9 K 9", None, 150),         # 玩家 Blackjack
    ("A A K K", None, 0),           # 雙方 Blackjack
    ("10 A 9 K", None, -100),       # 莊家 Blackjack
    ("10 10 9 8", "stand", 100),
    ("10 10 8 8", "stand", 0),
    ("10 10 6 6 K", "stand", 100),  # 莊家爆牌
    ("10 10 6 7 K", "hit", -100),   # 玩家爆牌
    ("5 10 6 7 K", "hit", 100),     # 補到 21 點自動停牌
    ("5 10 6 7 9", "double", 200),
    ("5 10 6 9 2", "double", -200),
])
def test_outcomes(wallet, monkeypatch, deck, action, change):
    game = bj.Blackjack(cards(deck))
    monkeypatch.setattr(casino.blackjack, "Blackjack", lambda: game)

    async def run():
        it = click()
        view = casino.BlackjackView(wallet, it, 100)
        await view.open()
        if action:
            first = it.response.send_message.await_args.kwargs
            assert len(first["files"]) == 1 and view.shown == 1 and not view.finished
            await getattr(view, action).callback(it)
        assert view.finished and view.shown == len(game.dealer)

    asyncio.run(run())
    assert wallet.balance(1, 2) == START + change


def test_double_without_money_keeps_playing(wallet, monkeypatch):
    game = bj.Blackjack(cards("5 10 6 7 9"))
    monkeypatch.setattr(casino.blackjack, "Blackjack", lambda: game)

    async def run():
        it = click()
        view = casino.BlackjackView(wallet, it, START)
        await view.open()
        await view.double.callback(it)
        assert not view.finished and len(game.player) == 2
        await view.on_timeout()
        assert view.finished

    asyncio.run(run())


def test_house_keeps_small_edge():
    """簡單打法（未滿 17 點就要牌）的長期返還率應低於 100%，但不離譜。"""
    rounds, paid = 40_000, 0
    for _ in range(rounds):
        game = bj.Blackjack()
        if not game.dealt_natural:
            while bj.total(game.player) < 17:
                game.hit()
            if bj.total(game.player) <= 21:
                game.dealer_play()
        paid += game.multiplier()
    assert 90 < paid / rounds < 98
