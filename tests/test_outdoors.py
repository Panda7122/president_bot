import asyncio
import io
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock

import pytest
from PIL import Image

from president_bot import outdoors as o
from president_bot.aquarium_image import FRAMES, draw_aquarium
from president_bot.catalog import catalog
from president_bot.cogs import outdoors as cog_o
from president_bot.wallet import STARTING_BALANCE as START
from president_bot.wallet import InsufficientFunds, Wallet

DAY = o.DAY


@pytest.fixture
def world():
    w = Wallet(":memory:")
    yield o.Outdoors(w, catalog())
    w.close()


def give(world, item, n=1, user=2):
    with world.db:
        world._put("bag", 1, user, item, n)


def names(items):
    return {x.id: n for x, n in items.items()}


def test_fishing_cooldown_and_catch(world):
    world.cast(1, 2, 1_000)
    with pytest.raises(o.OutdoorError, match="<t:1300:R>"):
        world.cast(1, 2, 1_299)
    world.cast(1, 3, 1_299), world.cast(1, 2, 1_300)
    for _ in range(50):
        assert world.catch(1, 2)[0].area is None
    assert sum(world.bag(1, 2).values()) == 50


def test_hunting(world, monkeypatch):
    forest, now = world.catalog.areas["森林"], 1_000
    monkeypatch.setattr(o.rng, "random", lambda: 0.649, raising=False)
    animal, cost, _ = world.hunt(1, 2, forest, now)
    assert animal.area == "森林" and cost == 0 and names(world.bag(1, 2)) == {animal.id: 1}
    with pytest.raises(o.OutdoorError):
        world.hunt(1, 2, forest, now + 1_799)
    monkeypatch.setattr(o.rng, "random", lambda: 0.65, raising=False)
    assert world.hunt(1, 2, forest, now + 1_800)[:2] == (None, 20) and world.wallet.balance(1, 2) == START - 20
    world.wallet._change(1, 2, -START + 25, "測試")
    assert world.hunt(1, 2, forest, now + 9_000)[:2] == (None, 5) and world.wallet.balance(1, 2) == 0


def test_work(world):
    jobs = world.catalog.jobs
    with pytest.raises(o.OutdoorError, match="10 次"):
        world.work(1, 2, jobs["雨天加成外送員"], 0)
    wages = [world.work(1, 2, jobs["米其林餐廳洗碗工"], i * 3_600)[0] for i in range(1, 11)]
    assert all(90 <= w <= 110 for w in wages) and world.wallet.balance(1, 2) == START + sum(wages)
    with pytest.raises(o.OutdoorError, match="下班"):
        world.work(1, 2, jobs["雨天加成外送員"], 10 * 3_600 + 5)
    assert world.worked(1, 2) == 10
    assert 126 <= world.work(1, 2, jobs["雨天加成外送員"], 20 * 3_600)[0] <= 154


def test_sell(world):
    give(world, "shark"), give(world, "small_fish", 3), give(world, "rabbit")
    assert list(names(world.bag(1, 2))) == ["shark", "rabbit", "small_fish"]
    assert world.sell(1, 2, "small_fish") == (3, 45)
    assert world.sell(1, 2) == (2, 535) and world.bag(1, 2) == {}
    assert world.wallet.balance(1, 2) == START + 580
    for item in (None, "shark", "沒有這個"):
        with pytest.raises(o.OutdoorError):
            world.sell(1, 2, item)


def test_aquarium_income(world):
    give(world, "shark", 2), give(world, "boot"), give(world, "rabbit")
    for item in ("boot", "rabbit", "crab", "x"):
        with pytest.raises(o.OutdoorError, match="沒有這種魚"):
            world.stock(1, 2, item, 0)
    world.stock(1, 2, "shark", 0)
    assert world.tank(1, 2, 0).daily == 50 and "shark" not in names(world.bag(1, 2))
    assert world.tank(1, 2, DAY // 2).earned == pytest.approx(25)
    assert world.collect(1, 2, DAY // 2) == 25
    with pytest.raises(o.OutdoorError, match="沒有門票"):
        world.collect(1, 2, DAY // 2)
    assert world.tank(1, 2, 9 * DAY).earned == 50  # 最多一天
    give(world, "golden_fish")
    world.stock(1, 2, "golden_fish", 9 * DAY)  # 新放的魚不會回溯計算
    assert world.tank(1, 2, 9 * DAY).earned == 50
    world.scoop(1, 2, "golden_fish", 9 * DAY), world.scoop(1, 2, "shark", 9 * DAY)
    assert world.tank(1, 2, 20 * DAY).earned == 50  # 上限變低，已累積的不會消失
    assert names(world.tank(1, 2, 20 * DAY).fish) == {"shark": 1} and names(world.bag(1, 2))["shark"] == 1


def test_aquarium_capacity(world):
    give(world, "small_fish", 30)
    assert world.stock(1, 2, "small_fish", 0)[1] == 5
    with pytest.raises(o.OutdoorError, match="滿了"):
        world.stock(1, 2, "small_fish", 0)
    assert world.expand(1, 2, 0) == 500
    with pytest.raises(InsufficientFunds):
        world.expand(1, 2, 0)
    world.wallet._change(1, 2, 10_000, "測試")
    world.expand(1, 2, 0), world.expand(1, 2, 0)
    with pytest.raises(o.OutdoorError, match="最大"):
        world.expand(1, 2, 0)
    assert world.stock(1, 2, "small_fish", 0)[1] == 15 and world.tank(1, 2, 0).size == 20


def test_economy_is_not_broken():
    """內附設定的每小時期望收入，避免改數字時不小心印鈔。"""
    data = catalog()

    def mean(area):
        items = [x for x in data.loot.values() if x.area == area]
        return sum(x.weight * x.price for x in items) / sum(x.weight for x in items)

    assert mean(None) * 3_600 / o.FISH_COOLDOWN < 500
    for a in data.areas.values():
        assert (mean(a.name) * a.success - a.injury * (100 - a.success)) / 100 * 2 < 300


def test_aquarium_image():
    fish = {x: 1 for x in catalog().loot.values() if x.tank}
    for tank in ({}, fish):
        image = Image.open(io.BytesIO(draw_aquarium(tank)))
        assert image.n_frames == FRAMES and image.info["loop"] == 0


# ---------- Discord ----------
def click(user=2):
    it = NS(guild_id=1, user=NS(id=user, display_name="小明", mention=f"<@{user}>"), response=AsyncMock())
    it.edit_original_response = AsyncMock()
    return it


@pytest.mark.parametrize("when,expected", [("early", "太早"), ("bite", "釣到"), ("never", "太慢")])
def test_fishing_rod(world, monkeypatch, when, expected):
    monkeypatch.setattr(cog_o.FishingRod, "WAIT", (0.02, 0.02))
    monkeypatch.setattr(cog_o.FishingRod, "REACT", 0.05)

    async def run():
        origin = click()
        rod = cog_o.FishingRod(world, origin)
        task = asyncio.create_task(rod.run())
        await asyncio.sleep(0)
        if when == "bite":
            while not rod.biting:
                await asyncio.sleep(0.001)
        it = click()
        if when != "never":
            await rod.pull.callback(it)
            again = click()
            await rod.pull.callback(again)  # 連按兩次只算一次
            assert "已經" in again.response.send_message.await_args.args[0]
        await task
        shown = it.response.edit_message if when != "never" else origin.edit_original_response
        assert expected in shown.await_args.kwargs["embed"].description
        assert sum(world.bag(1, 2).values()) == (when == "bite")

    asyncio.run(run())


def test_panels(world, monkeypatch):
    monkeypatch.setattr(cog_o.HuntPanel, "AIM_SECONDS", 0)

    async def run():
        cog = cog_o.OutdoorCog(NS(wallet=world.wallet))
        it = click()
        await cog.hunt.callback(cog, it)
        hunt = it.response.send_message.await_args.kwargs["view"]
        assert len(hunt.children) == 3 and not await hunt.interaction_check(click(3))
        it = click()
        await hunt.children[0].callback(it)
        assert "打獵" in it.edit_original_response.await_args.kwargs["embed"].title

        give(world, "shark", 7), give(world, "boot")
        for command, children in ((cog.work, 1), (cog.bag, 2), (cog.aquarium, 3)):
            it = click()
            await command.callback(cog, it)
            sent = it.response.send_message.await_args.kwargs
            assert len(sent["view"].children) == children, command.name
        tank = sent["view"]
        menu = tank.children[0]
        assert [x.value for x in menu.options] == ["shark"]
        menu._values = ["shark"]
        it = click()
        await menu.callback(it)
        shown = it.response.edit_message.await_args.kwargs
        assert "放進 5 隻" in shown["embed"].description and shown["attachments"][0].filename == "aquarium.gif"
        it = click(3)
        await cog.aquarium.callback(cog, it, NS(id=2, display_name="小明"))
        assert "可領" not in it.response.send_message.await_args.kwargs["embed"].description

    asyncio.run(run())
