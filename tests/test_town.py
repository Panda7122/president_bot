import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from president_bot import town as t
from president_bot.cogs import town as cog_town
from president_bot.wallet import DAILY_REWARD, InsufficientFunds, Wallet
from president_bot.wallet import STARTING_BALANCE as START


@pytest.fixture
def town():
    w = Wallet(":memory:")
    yield t.Town(w)
    w.close()


def give(town, amount, user=2):
    with town.db:
        town.wallet._change(1, user, amount, "測試")


def build(town, name, level):
    with town.db:
        town.db.execute("INSERT OR REPLACE INTO city_buildings (guild_id, building, level) VALUES (1, ?, ?)", (name, level))


def test_crops_earn_money():
    for c in t.CROPS.values():
        assert c.price > c.cost
    assert [t.farm_level(e) for e in (0, 29, 30, 90, 1_350)] == [1, 1, 2, 3, 10]


def test_grow_water_harvest(town):
    assert town.plant(1, 2, "小白菜", 99, 0) == 4
    with pytest.raises(t.TownError, match="沒有空地"):
        town.plant(1, 2, "小白菜", 1, 0)
    with pytest.raises(t.TownError, match="還沒有成熟"):
        town.harvest(1, 2, 599)
    assert town.water(1, 2, 0) == 4
    with pytest.raises(t.TownError, match="只能澆一次"):
        town.water(1, 2, 0)
    assert town.harvest(1, 2, 480) == (4, 64, 8, False)
    assert town.wallet.balance(1, 2) == START + 24
    with pytest.raises(t.TownError):
        town.harvest(1, 2, 10_000)


def test_locked_crop_partial_plant_and_expand(town):
    with pytest.raises(t.TownError, match="2 級"):
        town.plant(1, 2, "紅蘿蔔", 1, 0)
    give(town, -START + 25)
    assert town.plant(1, 2, "小白菜", 4, 0) == 2  # 只買得起兩份
    with pytest.raises(t.TownError, match="餘額不足"):
        town.plant(1, 2, "小白菜", 1, 0)
    with pytest.raises(InsufficientFunds):
        town.expand(1, 2)
    assert town.farm(1, 2).plots == 4
    give(town, 50_000)
    assert [town.expand(1, 2) for _ in range(8)] == [500 * i for i in range(1, 9)]
    with pytest.raises(t.TownError, match="最大"):
        town.expand(1, 2)
    town.harvest(1, 2, 600)
    assert town.farm(1, 2).plots == 12  # 收成不影響擴建


def test_city_level_up_needs_both(town):
    give(town, 10_000)
    assert town.donate(1, 2, "市政廳", 99_999) == (2_000, False)
    with pytest.raises(t.TownError, match="還缺建材"):
        town.donate(1, 2, "市政廳", 1)
    assert town.work(1, 2, "市政廳", 0) == (10, False)
    with pytest.raises(t.TownError, match="才能再上工"):
        town.work(1, 2, "市政廳", 3_599)
    assert town.work(1, 3, "市政廳", 0) == (10, True)
    state = town.building(1, "市政廳")
    assert (state.level, state.money, state.materials) == (1, 0, 0)
    assert town.contributors(1) == [(2, 2_000, 10), (3, 0, 10)]
    assert town.wallet.balance(1, 2) == START + 10_000 - 2_000 + 50


def test_city_hall_gates_others(town):
    with pytest.raises(t.TownError, match="市政廳升到 1 級"):
        town.donate(1, 2, "銀行", 1)
    build(town, "市政廳", 1)
    assert town.donate(1, 2, "銀行", 100) == (100, False)
    build(town, "市政廳", 10)
    with pytest.raises(t.TownError, match="最高等級"):
        town.donate(1, 2, "市政廳", 1)


def test_city_bonuses(town):
    build(town, "市政廳", 10), build(town, "農會", 5), build(town, "工廠", 3), build(town, "銀行", 2)
    town.plant(1, 2, "小白菜", 4, 0)
    assert town.harvest(1, 2, 600)[1] == 70
    assert town.work(1, 2, "警察局", 0)[0] == 13
    before = town.wallet.balance(1, 3)
    assert town.wallet.claim_daily(1, 3, bonus=town.bonus(1, "銀行"))
    assert town.wallet.balance(1, 3) == before + DAILY_REWARD + 100


def click(user=2):
    return SimpleNamespace(
        guild_id=1, user=SimpleNamespace(id=user, display_name="阿明", mention=f"<@{user}>"), response=AsyncMock(), edit_original_response=AsyncMock()
    )


def test_panels(town):
    async def run():
        cog = cog_town.TownCog(MagicMock(wallet=town.wallet))
        it = click()
        await cog.farm.callback(cog, it)
        panel = it.response.send_message.await_args.kwargs["view"]
        assert not await panel.interaction_check(click(9))
        act = click()
        await panel.plant(act, 1)
        assert "種下 1 格" in act.response.edit_message.await_args.kwargs["embed"].description
        early = click()
        await panel.harvest(early)
        assert "還沒有成熟" in early.response.send_message.await_args.args[0]
        visit = click(9)
        await cog.farm.callback(cog, visit, click(2).user)
        assert "view" not in visit.response.send_message.await_args.kwargs

        it = click()
        await cog.city.callback(cog, it)
        city = it.response.send_message.await_args.kwargs["view"]
        modal = cog_town.DonateModal(city)
        modal.amount._value = "500"
        gave = click(5)
        await modal.on_submit(gave)
        assert "500" in gave.response.edit_message.await_args.kwargs["embed"].description
        await city.ranking(click())

    asyncio.run(run())
