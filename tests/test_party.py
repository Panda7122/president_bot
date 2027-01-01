import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from president_bot.cogs import party
from president_bot.games import race
from president_bot.wallet import STARTING_BALANCE as START
from president_bot.wallet import Wallet


def click(user=1, channel=7):
    return SimpleNamespace(
        guild_id=1, channel_id=channel, user=SimpleNamespace(id=user),
        response=AsyncMock(), edit_original_response=AsyncMock(),
    )


def reply(it):
    return it.response.send_message.await_args.args[0]


@pytest.fixture
def wallet():
    w = Wallet(":memory:")
    yield w
    assert w.refund_open_bets() == 0  # 每局結束都不該留下未結算的賭注
    w.close()


@pytest.fixture(autouse=True)
def fast(monkeypatch):
    monkeypatch.setattr(party, "pause", AsyncMock())
    monkeypatch.setattr(party.RocketRound, "LOBBY_SECONDS", 0.1)
    monkeypatch.setattr(party.RaceRound, "LOBBY_SECONDS", 0.1)


def cog_for(wallet):
    return party.Party(MagicMock(wallet=wallet))


def crash_at(monkeypatch, value):
    monkeypatch.setattr(party.rules, "rocket_crash_point", lambda: value)


async def until(check):
    async with asyncio.timeout(3):
        while not check():
            await asyncio.sleep(0.005)


def test_rocket_players_settle_separately(wallet, monkeypatch):
    crash_at(monkeypatch, 103)  # 約 0.37 秒後爆炸

    async def run():
        cog = cog_for(wallet)
        flight = asyncio.create_task(cog.rocket.callback(cog, click(1), 100))
        await until(lambda: 7 in cog.rockets)
        game = cog.rockets[7]
        await cog.rocket.callback(cog, click(2), 200)  # 用指令加入同一局
        again = click(2)
        await cog.rocket.callback(cog, again, 200)
        assert "已經在" in reply(again)

        await until(lambda: game.launched)
        late, outsider = click(3), click(3)
        await cog.rocket.callback(cog, late, 50)
        assert "來不及" in reply(late)
        await game.press_jump(outsider)
        assert "沒有參加" in reply(outsider)
        await game.press_jump(click(2))
        twice = click(2)
        await game.press_jump(twice)
        assert "已經結算" in reply(twice)
        await asyncio.wait_for(flight, 3)
        assert 7 not in cog.rockets

    asyncio.run(run())
    assert wallet.balance(1, 1) == START - 100
    assert START <= wallet.balance(1, 2) <= START + 6
    assert wallet.balance(1, 3) == START


def test_rocket_ends_when_everyone_jumped(wallet, monkeypatch):
    crash_at(monkeypatch, 100_000)

    async def run():
        cog = cog_for(wallet)
        flight = asyncio.create_task(cog.rocket.callback(cog, click(1), 100))
        await until(lambda: 7 in cog.rockets and cog.rockets[7].launched)
        await cog.rockets[7].press_jump(click(1))
        await asyncio.wait_for(flight, 1)

    asyncio.run(run())


def test_only_host_can_start_early(wallet, monkeypatch):
    crash_at(monkeypatch, 100)
    monkeypatch.setattr(party.RocketRound, "LOBBY_SECONDS", 30)

    async def run():
        cog = cog_for(wallet)
        flight = asyncio.create_task(cog.rocket.callback(cog, click(1), 100))
        await until(lambda: 7 in cog.rockets)
        game = cog.rockets[7]
        await game.press_start(click(2))
        assert not game.start_now
        await game.press_start(click(1))
        await asyncio.wait_for(flight, 1)

    asyncio.run(run())


def test_poor_player_cannot_open_rocket(wallet):
    async def run():
        cog, it = cog_for(wallet), click(1)
        await cog.rocket.callback(cog, it, START + 1)
        assert "餘額不足" in reply(it) and not cog.rockets

    asyncio.run(run())


def test_error_mid_round_refunds(wallet, monkeypatch):
    async def run():
        cog = cog_for(wallet)
        monkeypatch.setattr(party.RocketRound, "play", AsyncMock(side_effect=RuntimeError))
        with pytest.raises(RuntimeError):
            await cog.rocket.callback(cog, click(1), 100)
        assert wallet.balance(1, 1) == START and not cog.rockets

    asyncio.run(run())


def test_race_pays_winners_only(wallet, monkeypatch):
    monkeypatch.setattr(race.Race, "run", lambda self: 2)

    async def run():
        cog, it = cog_for(wallet), click(1)
        task = asyncio.create_task(cog.horse_race.callback(cog, it))
        await until(lambda: 7 in cog.races)
        game = cog.races[7]
        second = click(2)
        await cog.horse_race.callback(cog, second)
        assert "已經有一場" in reply(second)
        modal = party.BetModal(game, 2, "押注")
        modal.amount._value = "1,00"
        await modal.on_submit(click(1))
        modal.amount._value = "abc"
        bad = click(2)
        await modal.on_submit(bad)
        assert "整數" in reply(bad)
        game.join(1, 50, 0)
        game.join(2, 300, 5)
        await asyncio.wait_for(task, 3)
        assert "冠軍：**絕影**" in it.edit_original_response.await_args.kwargs["embed"].description
        return game.race.multiplier(2)

    m = asyncio.run(run())
    assert wallet.balance(1, 1) == START - 150 + m
    assert wallet.balance(1, 2) == START - 300


def test_empty_race_is_cancelled(wallet):
    async def run():
        cog, it = cog_for(wallet), click(1)
        await cog.horse_race.callback(cog, it)
        assert "取消" in it.edit_original_response.await_args.kwargs["embed"].description

    asyncio.run(run())


def test_race_odds_and_animation():
    for _ in range(200):
        r = race.new_race()
        for i, w in enumerate(r.weights):
            assert 93 * sum(r.weights) < w * r.multiplier(i) <= 95 * sum(r.weights)
        winner = r.run()
        frames = race.race_positions(winner)
        assert [i for i, at in enumerate(frames[-1]) if at == race.TRACK] == [winner]
        assert all(max(f) < race.TRACK for f in frames[:-1])
        for before, after in zip(frames, frames[1:]):
            assert all(a <= b for a, b in zip(before, after))
