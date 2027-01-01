import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from president_bot.cogs import heist as cog_heist
from president_bot.games import heist as h
from president_bot.wallet import STARTING_BALANCE as START
from president_bot.wallet import Wallet

SHOP, BANK = h.TARGETS["便利商店"], h.TARGETS["中央銀行"]


def test_chances():
    safe, _, risky = h.EVENTS[0].options
    assert h.chance(safe, set(), SHOP, 0) == 75
    assert h.chance(safe, {"偵察"}, SHOP, 0) == 95
    assert h.chance(risky, {"打手"}, BANK, 10) == 35
    assert h.chance(risky, set(), BANK, 20) == h.MIN_CHANCE
    for event in h.EVENTS:
        assert len({o.role for o in event.options}) == 3 and {o.role for o in event.options} <= set(h.ROLES)
        assert all(len(o.text) <= 70 for o in event.options)


def test_vote_and_result(monkeypatch):
    game = h.Heist(SHOP, {1: "駭客"})
    assert game.decide({}) == 0 and game.decide({1: 2, 2: 2, 3: 0}) == 2
    monkeypatch.setattr(h.rng, "randrange", lambda _: 0)
    for _ in range(3):
        assert game.attempt(2)
    assert game.done and not game.caught and game.payout == 100 + 250 * 491 // 100
    monkeypatch.setattr(h.rng, "randrange", lambda _: 99)
    game = h.Heist(SHOP, {1: "駭客"})
    game.attempt(0), game.attempt(0)
    assert game.caught and game.payout == 0


def click(user=1):
    return SimpleNamespace(guild_id=1, channel_id=7, user=SimpleNamespace(id=user), response=AsyncMock(), edit_original_response=AsyncMock())


def said(it):
    return it.response.send_message.await_args.args[0]


@pytest.fixture
def cog(monkeypatch):
    monkeypatch.setattr(cog_heist, "pause", AsyncMock())
    monkeypatch.setattr(cog_heist.HeistRound, "LOBBY_SECONDS", 0.1)
    w = Wallet(":memory:")
    yield cog_heist.HeistCog(MagicMock(wallet=w))
    assert w.refund_open_bets() == 0
    w.close()


@pytest.mark.parametrize("roll,change", [(0, 450), (99, -150)])
def test_full_heist(cog, monkeypatch, roll, change):
    monkeypatch.setattr(h.rng, "randrange", lambda _: roll)

    async def run():
        task = asyncio.create_task(cog.rob.callback(cog, click(1), "珠寶店", "駭客"))
        async with asyncio.timeout(3):
            while 7 not in cog.rounds:
                await asyncio.sleep(0.002)
            game = cog.rounds[7]
            assert "打手" in game.enlist(2, "打手") and "改為司機" in game.enlist(2, "司機")
            while not task.done():
                if game.voting:
                    outsider = click(9)
                    await game.make_vote(0)(outsider)
                    assert "不是這次行動" in said(outsider)
                    await game.make_vote(0)(click(1))
                    await game.make_vote(0)(click(2))
                await asyncio.sleep(0.002)
            await task
        again = click(1)
        await cog.rob.callback(cog, again, "便利商店", "駭客")
        assert "風頭還沒過" in said(again) and not cog.rounds

    asyncio.run(run())
    assert [cog.wallet.balance(1, u) for u in (1, 2)] == [START + change] * 2


def test_too_few_people_refunds_without_cooldown(cog):
    it = click(1)
    asyncio.run(cog.rob.callback(cog, it, "中央銀行", "駭客"))
    assert "行動取消" in it.edit_original_response.await_args.kwargs["embed"].description
    assert cog.wallet.balance(1, 1) == START and cog.town.ready_at(1, 1, "搶劫") == 0


def test_nobody_votes(cog, monkeypatch):
    monkeypatch.setattr(cog_heist.HeistRound, "VOTE_SECONDS", 0.01)
    asyncio.run(cog.rob.callback(cog, click(1), "便利商店", "司機"))
