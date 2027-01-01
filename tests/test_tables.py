import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from president_bot.cogs import tables
from president_bot.games import liar, roulette
from president_bot.wallet import STARTING_BALANCE as START
from president_bot.wallet import Wallet


def click(user=1):
    return SimpleNamespace(guild_id=1, channel_id=7, user=SimpleNamespace(id=user), response=AsyncMock(), edit_original_response=AsyncMock())


def reply(it):
    return it.response.send_message.await_args.args[0]


async def until(check):
    async with asyncio.timeout(3):
        while not check():
            await asyncio.sleep(0.002)


@pytest.fixture
def cog(monkeypatch):
    monkeypatch.setattr(tables, "pause", AsyncMock())
    monkeypatch.setattr(tables.RouletteRound, "LOBBY_SECONDS", 0.1)
    monkeypatch.setattr(tables.LiarRound, "LOBBY_SECONDS", 0.1)
    w = Wallet(":memory:")
    yield tables.Tables(MagicMock(wallet=w))
    assert w.refund_open_bets() == 0
    w.close()


def test_roulette_bets_have_same_house_edge():
    for pick in [*roulette.OUTSIDE, 0, 17]:
        assert sum(roulette.multiplier(pick, n) for n in range(37)) == 3_600
    assert [p for p in [*roulette.OUTSIDE, *range(37)] if roulette.multiplier(p, 0)] == [0]


def test_roulette_round(cog, monkeypatch):
    monkeypatch.setattr(tables.roulette, "spin", lambda: 7)

    async def run():
        task = asyncio.create_task(cog.roulette.callback(cog, click()))
        await until(lambda: 7 in cog.roulettes)
        game = cog.roulettes[7]
        for number, ok in (("7", True), ("37", False), ("x", False)):
            modal = tables.NumberModal(game)
            modal.number._value, modal.amount._value = number, "10"
            it = click(1)
            await modal.on_submit(it)
            assert ("成功" in reply(it)) == ok
        game.join(2, 100, "紅"), game.join(2, 100, "雙"), game.join(3, 100, "1–12")
        await asyncio.wait_for(task, 3)

    asyncio.run(run())
    assert [cog.wallet.balance(1, u) for u in (1, 2, 3)] == [START + 350, START, START + 200]


def test_liar_rules():
    g = liar.LiarGame([1, 2, 3])
    g.turn, g.hands = 1, {1: [1, 5], 2: [5, 5], 3: [2, 3]}
    assert g.raise_to(3, 1) and g.raise_to(16, 2) and g.raise_to(0, 2)
    assert g.raise_to(4, 5) is None and g.turn == 2
    assert g.raise_to(4, 5) and g.raise_to(3, 6)
    assert g.actual() == 4 and g.challenge() == 2  # 喊的數量成立，抓的人輸
    assert g.raise_to(5, 5) is None and g.turn == 3
    assert g.challenge() == 2  # 不成立，被抓的人輸
    g.dice[2] = 1
    g.lose_die(2)
    assert g.alive == [1, 3] and g.turn == 3 and g.bid is None


def test_liar_full_game(cog):
    async def run():
        task = asyncio.create_task(cog.liar.callback(cog, click(1), 200))
        await until(lambda: 7 in cog.liars)
        game = cog.liars[7]
        await game.press_join(click(2))
        again = click(2)
        await game.press_join(again)
        assert "已經加入" in reply(again)
        await until(lambda: game.state)
        state = game.state
        look = click(1)
        await game.press_look(look)
        assert "你的骰子" in reply(look)
        # 先喊的人永遠喊全部骰子都是 6，對手永遠抓
        while not task.done():
            turn = state.turn
            if state.winner or game.revealing:
                await asyncio.sleep(0.002)
                continue
            if state.bid is None:
                wrong = click(3 - turn)
                await game.press_challenge(wrong)
                assert "不是你的回合" in reply(wrong)
                modal = tables.BidModal(game)
                modal.count._value, modal.face._value = str(state.total), "6"
                await modal.on_submit(click(turn))
            else:
                await game.press_challenge(click(turn))
            await asyncio.sleep(0.002)
        await task
        return state.winner

    winner = asyncio.run(run())
    assert cog.wallet.balance(1, winner) == START + 200
    assert cog.wallet.balance(1, 3 - winner) == START - 200


def test_liar_timeouts_finish_and_solo_refunds(cog, monkeypatch):
    monkeypatch.setattr(tables.LiarRound, "TURN_SECONDS", 0.005)

    async def run(second):
        task = asyncio.create_task(cog.liar.callback(cog, click(1), 200))
        await until(lambda: 7 in cog.liars)
        if second:
            cog.liars[7].join(2, 200)
        await asyncio.wait_for(task, 5)

    asyncio.run(run(False))
    assert cog.wallet.balance(1, 1) == START
    asyncio.run(run(True))
    assert cog.wallet.balance(1, 1) + cog.wallet.balance(1, 2) == START * 2


def c(*ranks):
    return tables.gate.deal([(r, "♠") for r in ranks])


def test_gate_rules():
    assert c("9", "3", "5").result() == 1
    assert c("3", "9", "J").result() == -1
    assert c("3", "9", "9").result() == -2
    assert c("A", "K", "7").result() == 1
    assert c("5", "5", "9").result("上") == 1 and c("5", "5", "9").result("下") == -1
    assert c("5", "5", "5").result("上") == -3


@pytest.mark.parametrize("cards,bet,first,second", [
    (("3", "9", "5"), 400, 200, -200),   # 第一人把彩池射光
    (("3", "9", "9"), 100, -200, 200),   # 每次撞柱，兩人賠的一樣多時平分
])
def test_gate_game_is_zero_sum(cog, monkeypatch, cards, bet, first, second):
    monkeypatch.setattr(tables.gate, "deal", lambda real=tables.gate.deal: real([(r, "♠") for r in cards]))

    async def run():
        task = asyncio.create_task(cog.dragon_gate.callback(cog, click(1), 200))
        await until(lambda: 7 in cog.gates)
        game = cog.gates[7]
        game.join(2, 200)
        seen = -1
        while not task.done():
            if game.players and game.turn > seen and not game.message:
                seen = game.turn
                assert "不是你的回合" in game.shoot(3 - game.shooter, seen, 1, "")
                assert "目前彩池" in game.shoot(game.shooter, seen, game.pot + 1, "")
                if game.shooter == 1 and seen < 2:
                    modal = tables.ShotModal(game, seen, "")
                    modal.amount._value = str(bet)
                    await modal.on_submit(click(1))
                    assert game.shoot(1, seen, 1, "")  # 同一手不能射兩次
                else:
                    await game.press_pass(click(game.shooter))
            await asyncio.sleep(0.001)
        await task

    asyncio.run(run())
    change = [cog.wallet.balance(1, u) - START for u in (1, 2)]
    assert sum(change) == 0
    assert change == ([first, second] if cards[2] == "5" else [-100, 100])


def test_gate_error_restores_everyone(cog, monkeypatch):
    async def run():
        task = asyncio.create_task(cog.dragon_gate.callback(cog, click(1), 200))
        await until(lambda: 7 in cog.gates)
        game = cog.gates[7]
        game.join(2, 200)
        await until(lambda: game.players and game.turn == 0)
        game.shoot(1, 0, 10, "上")
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    asyncio.run(run())
    assert [cog.wallet.balance(1, u) for u in (1, 2)] == [START, START]
