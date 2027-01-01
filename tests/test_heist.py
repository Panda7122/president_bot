import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from president_bot.cogs import heist as cog_heist
from president_bot.games import heist as h
from president_bot.wallet import STARTING_BALANCE as START
from president_bot.wallet import Wallet

SHOP, BANK = h.TARGETS["便利商店"], h.TARGETS["中央銀行"]


def fixed(monkeypatch, *rolls):
    """指定每關的骰子，0 一定成功，99 一定失敗；每個階段都遇到第一個事件。"""
    it = iter(rolls)
    monkeypatch.setattr(h, "rng", SimpleNamespace(randrange=lambda _: next(it), choice=lambda items: items[0]))


def test_events():
    assert [p.name for p in h.PHASES] == ["潛行", "駭客", "強攻", "逃脫"]
    for phase, role in zip(h.PHASES, ("潛行者", "駭客", "強攻手", "車手")):
        assert len(phase.events) == 3
        for event in phase.events:
            safe, other, risky = event.options
            assert safe.role == risky.role == role != other.role in h.ROLES
            assert all(len(o.text) <= 70 for o in event.options)


def test_chances(monkeypatch):
    fixed(monkeypatch)
    assert h.chance(0, SHOP) == 70 and h.chance(2, BANK, 10) == h.MIN_CHANCE and h.chance(0, SHOP, 0, 50) == h.MAX_CHANCE
    game = h.Heist(BANK, {1: "潛行者", 2: "潛行者", 3: "車手"}, police=2, tool=10, levels={1: 3, 2: 7, 3: 5})
    assert game.performer(0) == 2 and game.chance(0) == 70 - 20 - 2 + 10 + 15 + 7  # 由能力最高的人負責
    assert game.performer(1) is None and game.chance(1) == 55 - 20 - 2 + 10
    game.stage = 3
    assert game.chance(0) == 70 - 20 - 2 + 10 + 15 + 5


def test_license_only_helps_drivers_escape(monkeypatch):
    fixed(monkeypatch)
    game = h.Heist(BANK, {1: "車手", 2: "車手", 3: "潛行者"}, levels={1: 9, 2: 0, 3: 0}, licensed={2, 3})
    assert game.chance(0) == 70 - 20 + 15  # 潛行者的駕照沒有用
    game.stage = 3
    assert game.performer(0) == 2 and game.chance(0) == 70 - 20 + 15 + h.LICENSE_BONUS
    game.licensed = set()
    assert game.performer(0) == 1 and game.chance(0) == 70 - 20 + 15 + 9


def test_vote_and_result(monkeypatch):
    fixed(monkeypatch, 0, 0, 0, 0, 99, 99)
    game = h.Heist(SHOP, {1: "駭客"})
    assert game.decide({}) == 0 and game.decide({1: 2, 2: 2, 3: 0}) == 2
    assert all(game.attempt(2) for _ in range(4))
    assert game.done and not game.caught and game.payout(1) == 100 + 250 * 654 // 100
    game = h.Heist(SHOP, {1: "駭客"})
    game.attempt(0), game.attempt(0)
    assert game.caught and game.done and game.payout(1) == 0


def test_failed_escape_drops_half(monkeypatch):
    for shields, loot in ((0, 125), (1, 250)):
        fixed(monkeypatch, 0, 0, 0, 99)
        game = h.Heist(SHOP, {1: "駭客"}, shields=shields)
        for _ in range(4):
            game.attempt(0)
        assert game.done and not game.caught and game.payout(1) == 100 + loot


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


@pytest.mark.parametrize("roll,change", [(0, 550), (99, -150)])
def test_full_heist(cog, monkeypatch, roll, change):
    fixed(monkeypatch, *[roll] * 4)
    levels = cog_heist.Abilities(cog.items.wallet)
    levels.db.execute("INSERT INTO licenses VALUES (1, 2)")

    async def run():
        task = asyncio.create_task(cog.rob.callback(cog, click(1), "珠寶店", "駭客"))
        async with asyncio.timeout(3):
            while 7 not in cog.rounds:
                await asyncio.sleep(0.002)
            game = cog.rounds[7]
            assert "強攻手" in game.enlist(2, "強攻手") and "改為車手" in game.enlist(2, "車手")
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
    assert [cog.items.wallet.balance(1, u) for u in (1, 2)] == [START + change] * 2
    exp = 15 if roll == 0 else 8
    assert levels.exp(1, 1)["技術"] == levels.exp(1, 2)["駕駛"] == exp and levels.exp(1, 2)["力量"] == 0


@pytest.mark.parametrize("licensed", [False, True])
def test_driver_license_is_optional(cog, monkeypatch, licensed):
    monkeypatch.setattr(cog_heist.HeistRound, "VOTE_SECONDS", 0.01)
    if licensed:
        cog_heist.Abilities(cog.items.wallet).db.execute("INSERT INTO licenses VALUES (1, 1)")

    async def run():
        game = cog_heist.HeistRound(cog.items, cog.town, click(1), SHOP)
        assert "車手的身分加入" in game.enlist(1, "車手") and ("有駕照" in game.embed().description.split("出發")[1]) == licensed
        game.redraw = AsyncMock()
        await game.play()
        return game

    assert asyncio.run(run()).heist.licensed == ({1} if licensed else set())


def test_too_few_people_refunds_without_cooldown(cog):
    it = click(1)
    asyncio.run(cog.rob.callback(cog, it, "中央銀行", "駭客"))
    assert "行動取消" in it.edit_original_response.await_args.kwargs["embed"].description
    assert cog.items.wallet.balance(1, 1) == START and cog.town.ready_at(1, 1, "搶劫") == 0


def test_nobody_votes(cog, monkeypatch):
    monkeypatch.setattr(cog_heist.HeistRound, "VOTE_SECONDS", 0.01)
    asyncio.run(cog.rob.callback(cog, click(1), "便利商店", "潛行者"))


# ---------- 道具 ----------
def test_item_effects(monkeypatch):
    fixed(monkeypatch, 99, 99, 0, 0)
    game = h.Heist(SHOP, {1: "駭客", 2: "強攻手"}, shields=1, bags={1: 30})
    game.attempt(0)
    assert game.alarms == 0
    game.attempt(0)
    assert game.alarms == 1
    game.attempt(0), game.attempt(0)
    assert game.payout(1) == 100 + 325 and game.payout(2) == 100 + 250


def give(cog, user, *ids):
    for i in ids:
        good = cog.items.catalog.shop[i]
        cog.items.wallet._change(1, user, good.price, "測試")
        cog.items.buy(1, user, good)


def left(cog, user):
    return {g.id for g in cog.items.owned(1, user)}


def jewel_round(cog, *bringing):
    game = cog_heist.HeistRound(cog.items, cog.town, click(1), h.TARGETS["珠寶店"])
    game.enlist(1, "駭客"), game.enlist(2, "強攻手")
    for user in bringing:
        assert "會帶" in game.bring(user)
    return game


def test_bring_messages(cog):
    async def run():
        give(cog, 1, "big_bag")
        game = jewel_round(cog, 1)
        assert "🧰" in game.embed().description
        assert "不帶" in game.bring(1) and not game.bringing
        assert "商店" in game.bring(2) and "先選擇角色" in game.bring(3)
        game.open = False
        assert "來不及" in game.bring(1)

    asyncio.run(run())
    assert cog.items.wallet.refund_open_bets() == 2


def test_items_are_used_in_heist(cog, monkeypatch):
    monkeypatch.setattr(cog_heist.HeistRound, "VOTE_SECONDS", 0.01)
    fixed(monkeypatch, 99, 0, 0, 0)
    give(cog, 1, "master_key", "smoke_bomb", "big_bag"), give(cog, 2, "master_key", "big_bag")

    async def run():
        game = jewel_round(cog, 1, 2)
        game.redraw = AsyncMock()
        await game.play()
        return game

    game = asyncio.run(run())
    assert game.heist.tool == 10 and game.heist.alarms == 0
    assert left(cog, 1) == set() and left(cog, 2) == {"master_key"}  # 全隊道具只用掉一個
    assert [cog.items.wallet.balance(1, u) for u in (1, 2)] == [START + 550 + 165] * 2
    text = game.embed().description
    assert "煙霧擋下" in text and "技術經驗 +15" in text and len(text) < 4096 and "多拿 **165**" in text and "萬能鑰匙" in text


@pytest.mark.parametrize("broken", [False, True])
def test_items_and_gear_return_when_cancelled_or_broken(cog, monkeypatch, broken):
    give(cog, 1, "smoke_bomb", "big_bag")
    game = jewel_round(cog, 1)
    if broken:
        game.run_stages = AsyncMock(side_effect=RuntimeError)
        with pytest.raises(RuntimeError):
            asyncio.run(game.run())
        assert game.heist.shields == 1  # 真的用過才歸還
    else:
        game.target = BANK  # 人數不足
        asyncio.run(game.run())
    assert left(cog, 1) == {"smoke_bomb", "big_bag"}
    assert [cog.items.wallet.balance(1, u) for u in (1, 2)] == [START] * 2


def test_items_stay_home_unless_brought(cog, monkeypatch):
    monkeypatch.setattr(cog_heist.HeistRound, "VOTE_SECONDS", 0.01)
    give(cog, 1, "big_bag")
    asyncio.run(jewel_round(cog).run())
    assert left(cog, 1) == {"big_bag"}
