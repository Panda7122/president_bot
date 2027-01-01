import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from president_bot.cogs import bigtwo as cog_big
from president_bot.games import bigtwo as b
from president_bot.wallet import Wallet


def cards(text):
    return [(c[:-1], {"c": "♣", "d": "♦", "h": "♥", "s": "♠"}[c[-1]]) for c in text.split()]


def kind(text):
    return b.classify(cards(text))


@pytest.mark.parametrize("text,name", [
    ("3c", "單張"), ("3c 3d", "對子"), ("3c 4d 5c 6c 7c", "順子"), ("10c Jd Qc Kc Ac", "順子"), ("3c 3d 3h 9c 9d", "葫蘆"),
    ("3c 3d 3h 3s 9d", "鐵支"), ("3c 4c 5c 6c 7c", "同花順"),
])
def test_kinds(text, name):
    assert kind(text)[0] == name


@pytest.mark.parametrize("text", ["3c 4c", "3c 3d 3h", "Jc Qd Kc Ac 2c", "Qc Kd Ac 2c 3c", "3c 5c 7c 9c Jc", "3c 3d 4c 4d 5c", "3c 3d 3h 3s"])
def test_illegal(text):
    assert kind(text) is None


def test_ordering():
    for small, big in (
        ("3s", "4c"), ("3c", "3d"), ("As", "2c"), ("Kh Ks", "2c 2d"), ("5c 5h", "5d 5s"),
        ("Ac 2d 3c 4c 5c", "3c 4d 5c 6c 7c"), ("10c Jd Qc Kc Ac", "2c 3d 4c 5c 6c"), ("3c 4d 5c 6c 7c", "3d 4d 5c 6c 7d"),
        ("3c 3d 3h 2c 2d", "4c 4d 4h 5c 5d"), ("2s", "3c 3d 3h 3s 9d"), ("2c 2d 2h 2s 9d", "3c 4c 5c 6c 7c"),
    ):
        assert b.beats(kind(big), kind(small)) and not b.beats(kind(small), kind(big))
    assert not b.beats(kind("4c 4d"), kind("3c"))


def test_turn_flow():
    g = b.BigTwo([1, 2, 3], [cards("4c 9c 2s"), cards("3c 5d"), cards("8c 8d")])
    assert g.turn == 2
    with pytest.raises(ValueError, match="第一手"):
        g.play(cards("5d"))
    with pytest.raises(ValueError, match="不能 Pass"):
        g.skip()
    g.play(cards("3c"))
    with pytest.raises(ValueError, match="壓不過"):
        g.play(cards("8c 8d"))
    g.skip()
    g.play(cards("4c"))
    assert g.passed == [] and g.turn == 2
    g.skip(), g.skip()
    assert g.turn == 1 and not g.table  # 其他人都 Pass，重新出牌
    g.play(cards("9c")), g.skip(), g.skip()
    g.play(cards("2s"))
    assert g.winner == 1


def test_auto_play_always_finishes():
    for n in (2, 3, 4):
        g = b.BigTwo(list(range(1, n + 1)))
        assert sum(map(len, g.hands.values())) == 13 * n
        for _ in range(400):
            if g.winner:
                break
            g.auto()
        assert g.winner


def click(user):
    it = SimpleNamespace(guild_id=1, channel_id=7, user=SimpleNamespace(id=user), response=AsyncMock(), client=MagicMock())
    it.original_response = AsyncMock(return_value=SimpleNamespace(id=5))
    it.client.get_partial_messageable.return_value.get_partial_message.return_value.edit = AsyncMock()
    return it


@pytest.fixture
def records():
    w = Wallet(":memory:")
    yield cog_big.Records(w)
    w.close()


async def until(check):
    async with asyncio.timeout(3):
        while not check():
            await asyncio.sleep(0.002)


def test_table_flow(records, monkeypatch):
    hands = [cards("3c 9c"), cards("4c 5c")]
    monkeypatch.setattr(cog_big.bigtwo, "BigTwo", lambda players, real=b.BigTwo: real(players, hands))

    async def run():
        table = cog_big.BigTwoTable(records, click(1))
        task = asyncio.create_task(table.run())
        await until(lambda: table.message)
        alone = click(1)
        await table.press_start(alone)
        assert "至少" in alone.response.send_message.await_args.args[1 - 1]
        await table.press_join(click(2))
        await table.press_start(click(1))
        await until(lambda: table.game)
        opened = click(1)
        await table.press_hand(opened)
        sent = opened.response.send_message.await_args.kwargs
        assert sent["ephemeral"] and len(sent["files"]) == 1
        one, two = cog_big.HandPanel(table, 1), cog_big.HandPanel(table, 2)
        early = click(2)
        two.chosen = cards("4c")
        await two.play(early)
        assert "還沒輪到你" in early.response.edit_message.await_args.kwargs["content"]
        one.chosen = cards("3c")
        await one.play(click(1))
        await two.skip(click(2))
        one.chosen = cards("9c")
        await one.play(click(1))
        await asyncio.wait_for(task, 2)
        assert table.over

    asyncio.run(run())
    assert records.of(1, 1) == [("大老二", 1, 0, 0)] and records.of(1, 2) == [("大老二", 0, 1, 0)]


def test_abandoned_table_is_not_recorded(records, monkeypatch):
    monkeypatch.setattr(cog_big.BigTwoTable, "TURN_SECONDS", 0.005)

    async def run():
        table = cog_big.BigTwoTable(records, click(1))
        table.players, table.started = [1, 2], True
        await asyncio.wait_for(table.run(), 3)
        assert table.over and table.game.winner is None

    asyncio.run(run())
    assert records.of(1, 1) == []
