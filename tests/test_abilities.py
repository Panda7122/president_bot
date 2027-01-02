import asyncio
from datetime import datetime
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, MagicMock

import pytest

from president_bot import abilities as a
from president_bot import outdoors as o
from president_bot.catalog import catalog
from president_bot.cogs import abilities as cog_a
from president_bot.cogs import boards
from president_bot.cogs import outdoors as cog_o
from president_bot.cogs import shop as cog_s
from president_bot.shop import Items
from president_bot.wallet import STARTING_BALANCE as START
from president_bot.wallet import TAIPEI, InsufficientFunds, Wallet

LICENSE = catalog().shop["license"]


@pytest.fixture
def skills():
    w = Wallet(":memory:")
    yield a.Abilities(w)
    w.close()


def set_level(skills, user, **levels):
    for name, level in levels.items():
        skills.db.execute("INSERT OR REPLACE INTO abilities VALUES (1, ?, ?, ?, '', 0)", (user, name, a.level_exp(level)))
    skills.db.commit()


def click(user=2):
    who = NS(id=user, display_name="小明", mention=f"<@{user}>", bot=False)
    return NS(guild_id=1, user=who, response=AsyncMock(), edit_original_response=AsyncMock())


def test_levels_and_daily_limit(skills):
    assert [a.level_of(x) for x in (0, 9, 10, 29, 30, 2_099, 2_100, 9_999)] == [0, 0, 1, 1, 2, 19, 20, 20]
    day = lambda n: datetime(2026, 1, n, 12, tzinfo=TAIPEI)  # noqa: E731
    assert "+8" in skills._train(1, 2, "技術", 8, day(1)) and "升到 **1** 級" in skills._train(1, 2, "技術", 8, day(1))
    skills._train(1, 2, "技術", 40, day(1))
    assert "+4" in skills._train(1, 2, "技術", 40, day(1)) and skills._train(1, 2, "技術", 8, day(1)) == ""
    assert "耐心" in skills._train(1, 2, "耐心", 3, day(1))  # 各能力分開計算
    assert skills._train(1, 2, "技術", 8, day(2)) and skills.exp(1, 2)["技術"] == 68 and skills.exp(1, 3)["技術"] == 0
    set_level(skills, 2, 技術=20)
    assert skills._train(1, 2, "技術", 8, day(3)) == ""


def test_license(skills, monkeypatch):
    with pytest.raises(InsufficientFunds):
        skills.exam(1, 2, 10_000, 40)
    assert not skills.licensed(1, 2)
    skills.wallet._change(1, 2, 20_000, "測試")
    monkeypatch.setattr(a.rng, "randrange", lambda _: 45, raising=False)
    assert not skills.exam(1, 2, 10_000, 40) and not skills.licensed(1, 2)
    set_level(skills, 2, 駕駛=3)
    assert skills.pass_rate(1, 2, 40) == 46 and skills.exam(1, 2, 10_000, 40) and skills.licensed(1, 2)
    with pytest.raises(a.AbilityError, match="已經有"):
        skills.exam(1, 2, 10_000, 40)
    assert skills.wallet.balance(1, 2) == START and skills.pass_rate(1, 2, 90) == 95


def test_license_in_shop(skills, monkeypatch):
    async def run():
        assert LICENSE.price == 10_000
        skills.wallet._change(1, 2, 10_000, "測試")
        items = Items(skills.wallet, catalog())
        panel = cog_s.ShopPanel(items, click())
        panel.good = LICENSE
        panel.build()
        assert "40%" in panel.embed().description and "報考" in panel.children[1].label
        monkeypatch.setattr(a.rng, "randrange", lambda _: 0, raising=False)
        await panel.buy(click())
        assert "考過了" in panel.note and "已經有駕照" in panel.embed().description and items.owned(1, 2) == {}
        again = click()
        await panel.buy(again)
        assert "已經有" in again.response.send_message.await_args.args[0] and skills.wallet.balance(1, 2) == START

    asyncio.run(run())


def test_fishing_and_hunting_use_abilities(skills, monkeypatch):
    world = o.Outdoors(skills.wallet, catalog())
    areas = world.catalog.areas
    assert world.hunt_rate(1, 2, areas["深山"]) == 40
    set_level(skills, 2, 力量=20, 潛行=15, 耐心=20)
    assert world.hunt_rate(1, 2, areas["深山"]) == 57 and world.hunt_rate(1, 2, areas["草原"]) == 95
    assert cog_o.FishingRod(world, click()).react == 7 and cog_o.FishingRod(world, click(3)).react == 5
    fish = sorted((x for x in world.catalog.loot.values() if x.area is None), key=lambda x: x.price)
    for roll, expected in ((0.39, fish[-1]), (0.41, fish[0])):
        picks = iter([fish[0], fish[-1]])
        monkeypatch.setattr(world, "_pick", lambda area: next(picks))
        monkeypatch.setattr(o.rng, "random", lambda: roll, raising=False)
        assert world.catch(1, 2)[0] == expected


def test_activities_train(skills, monkeypatch):
    world = o.Outdoors(skills.wallet, catalog())
    monkeypatch.setattr(o.rng, "random", lambda: 0.0, raising=False)
    assert "耐心經驗 +3" in world.catch(1, 2)[1]
    note = world.hunt(1, 2, world.catalog.areas["草原"], 1_000)[2]
    assert "力量經驗 +6" in note and "潛行經驗 +6" in note
    assert "耐心經驗 +10" in world.work(1, 2, world.catalog.jobs["米其林餐廳洗碗工"], 1_000)[1]
    boards.Records(skills.wallet).add(1, "圍棋", [2, 3], 0)
    assert skills.exp(1, 2) == {"力量": 6, "潛行": 6, "技術": 8, "駕駛": 0, "耐心": 13} and skills.exp(1, 3)["技術"] == 8
    assert {j.train for j in world.catalog.jobs.values()} == set(a.ABILITIES)  # 每項能力都有工作可以訓練


def test_ability_command(skills):
    async def run():
        cog, it = cog_a.AbilityCog(MagicMock(wallet=skills.wallet)), click()
        set_level(skills, 2, 力量=20, 駕駛=2)
        await cog.show.callback(cog, it, None)
        text = it.response.send_message.await_args.kwargs["embed"].description
        assert "力量 20 級" in text and "滿級" in text and "駕駛 2 級" in text and "0/30" in text and "外送員" in text and "沒有，可以到" in text

    asyncio.run(run())
