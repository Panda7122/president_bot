import asyncio
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, MagicMock

import discord
import pytest

from president_bot import monsters as m
from president_bot import shop as s
from president_bot.catalog import Good, catalog
from president_bot.cogs import monsters as cog_m
from president_bot.cogs import shop as cog_s
from president_bot.outdoors import OutdoorError
from president_bot.wallet import STARTING_BALANCE as START
from president_bot.wallet import InsufficientFunds, Wallet

GOODS = catalog().shop


@pytest.fixture
def wallet():
    w = Wallet(":memory:")
    yield w
    w.close()


@pytest.fixture
def items(wallet):
    return s.Items(wallet, catalog())


def http_error():
    return discord.HTTPException(NS(status=403, reason="x"), "x")


def click(user=2, **extra):
    who = NS(id=user, display_name="小明", mention=f"<@{user}>", display_avatar=NS(url="https://x/y.png"), roles=[], add_roles=AsyncMock())
    it = NS(guild_id=1, user=who, response=AsyncMock(), channel=NS(send=AsyncMock()), client=MagicMock(), **extra)
    it.edit_original_response = AsyncMock()
    return it


# ---------- 打怪 ----------
@pytest.fixture
def plain(monkeypatch):
    """固定傷害 10，不爆擊。"""
    monkeypatch.setattr(m, "rng", NS(randint=lambda a, b: 10, random=lambda: 0.5, choice=lambda x: x[0], choices=lambda x, w: x[:1]))


def test_attack_bonus_and_cooldown(wallet, plain):
    rules = m.Monsters(wallet, catalog())
    fight = m.Fight(catalog().monsters["trex"], 1800, 2_000)
    assert rules.attack(1, 2, fight, 1_000) == 10
    with pytest.raises(m.BattleError, match="還要 1 秒"):
        rules.attack(1, 2, fight, 1_009.5)
    rules.items.buy(1, 2, GOODS["wooden_sword"]), rules.items.buy(1, 2, GOODS["hero_sword"])
    assert rules.attack(1, 2, fight, 1_010) == 22  # 先用最好的
    assert rules.items.owned(1, 2)[GOODS["hero_sword"]] == 49 and rules.items.owned(1, 2)[GOODS["wooden_sword"]] == 30
    wallet._change(1, 2, 30_000, "測試")
    rules.pets.adopt(1, 2, catalog().pets["cat"], "貓", 1_020)
    wallet.db.execute("UPDATE owned_pets SET exp = 400")
    assert rules.attack(1, 2, fight, 1_020) == 27  # 5 級寵物
    wallet.db.execute("UPDATE owned_pets SET mood = 10")
    assert rules.attack(1, 2, fight, 1_030) == 22
    with pytest.raises(m.BattleError, match="不在了"):
        rules.attack(1, 3, fight, 2_000)


def test_reward_split(wallet, plain):
    rules = m.Monsters(wallet, catalog())
    fight = m.Fight(catalog().monsters["slime"], 25, 2_000)
    rules.attack(1, 2, fight, 0), rules.attack(1, 3, fight, 0)
    assert rules.attack(1, 2, fight, 10) == 5 and fight.over  # 不會超過剩餘血量
    assert rules.reward(1, fight) == {2: 90, 3: 60}
    assert rules.abilities.exp(1, 3)["力量"] == 5
    assert wallet.balance(1, 2) == START + 90 and m.split_reward(100, {}) == {}


def test_prices_do_not_print_money():
    data = catalog()
    total = sum(x.weight for x in data.monsters.values())
    elite = 1 + m.ELITE_CHANCE * (m.ELITE_REWARD - 100) / 100
    assert elite * sum(x.weight * x.reward for x in data.monsters.values()) / total < GOODS["summon_scroll"].price
    assert all((g.low + g.high) / 2 < g.price for g in GOODS.values() if g.type == "money")


def monster_cog(wallet):
    channel = NS(id=7, mention="<#7>", send=AsyncMock(return_value=NS(edit=AsyncMock())))
    bot = MagicMock(wallet=wallet, guilds=[NS(id=1)])
    bot.get_channel.side_effect = lambda i: channel if i == 7 else None
    return cog_m.MonsterCog(bot), channel


def test_spawn_needs_channel_time_and_chat(wallet, monkeypatch):
    async def run():
        cog, channel = monster_cog(wallet)
        await cog.step(0)
        assert cog.next == {}
        admin = click()
        admin.user.guild_permissions = NS(manage_guild=False)
        await cog.set_channel.callback(cog, admin, channel)
        assert cog.settings.get(1, cog_m.SETTING) is None
        admin.user.guild_permissions = NS(manage_guild=True)
        await cog.set_channel.callback(cog, admin, channel)
        await cog.step(0)
        assert 1_800 <= cog.next[1] <= 5_400
        await cog.step(6_000)
        assert not channel.send.called  # 沒有人聊天
        cog.chatted[7] = 5_500
        await cog.step(6_000)
        channel.send.assert_awaited_once()
        with pytest.raises(m.BattleError, match="已經有"):
            await cog.spawn(1, channel)
        await cog.step(20_000)
        channel.send.assert_awaited_once()
        await cog.cog_unload()
        await cog.set_channel.callback(cog, admin, None)
        assert cog.settings.get(1, cog_m.SETTING) == ""

    asyncio.run(run())


@pytest.mark.parametrize("win", [True, False])
def test_battle_ends(wallet, plain, monkeypatch, win):
    monkeypatch.setattr(cog_m.Battle, "REFRESH_SECONDS", 0)

    async def run():
        cog, channel = monster_cog(wallet)
        start = cog.rules.start
        monkeypatch.setattr(cog.rules, "start", lambda now: m.Fight(start(now).monster, 20, now + (60 if win else 1)))
        await cog.spawn(1, channel)
        battle = channel.send.await_args.kwargs["view"]
        for user in (2, 3) if win else (2,):
            await battle.attack.callback(click(user))
            await asyncio.sleep(0.01)
        again = click(2)
        await battle.attack.callback(again)
        assert again.response.send_message.await_args.kwargs["ephemeral"]
        await asyncio.wait_for(cog.battles[1] if 1 in cog.battles else asyncio.sleep(0), 3)
        last = channel.send.return_value.edit.await_args.kwargs
        assert last["view"] is None and ("擊倒" in last["embed"].title) == win and 1 not in cog.battles and cog.next[1]

    asyncio.run(run())
    assert wallet.balance(1, 2) == START + (75 if win else 0)


def test_spawn_failure_is_released(wallet):
    async def run():
        cog, channel = monster_cog(wallet)
        channel.send.side_effect = http_error()
        with pytest.raises(m.BattleError, match="無法在這個頻道"):
            await cog.spawn(1, channel)
        assert cog.battles == {}

    asyncio.run(run())


# ---------- 道具 ----------
def test_items_stack_and_run_out(items):
    drink = GOODS["energy_drink"]
    items.buy(1, 2, drink), items.buy(1, 2, drink)
    assert items.owned(1, 2) == {drink: 2} and items.wallet.balance(1, 2) == START - 400
    items.spend(1, 2, drink), items.spend(1, 2, drink)
    with pytest.raises(s.ShopError, match="沒有.*提神飲料"):
        items.spend(1, 2, drink)
    items.wallet._change(1, 2, -500, "測試")
    with pytest.raises(InsufficientFunds):
        items.buy(1, 2, drink)
    assert items.owned(1, 2) == {}


def test_bait_refresh_and_money(wallet):
    cog = cog_s.ShopCog(NS(wallet=wallet))
    world, items = cog.outdoors, cog.items
    items.buy(1, 2, GOODS["bait"])
    for _ in range(10):
        world.catch(1, 2)
    assert items.owned(1, 2) == {}
    world.catch(1, 2)
    items.buy(1, 2, GOODS["energy_drink"]), items.buy(1, 2, GOODS["lucky_bag"])
    world.cast(1, 2, 1_000)
    with pytest.raises(OutdoorError):
        world.cast(1, 2, 1_001)
    cog.use_now(1, 2, GOODS["energy_drink"])
    world.cast(1, 2, 1_001)
    before = wallet.balance(1, 2)
    cog.use_now(1, 2, GOODS["lucky_bag"])
    assert 20 <= wallet.balance(1, 2) - before <= 340
    with pytest.raises(s.ShopError):
        cog.use_now(1, 2, GOODS["lucky_bag"])


def test_item_panel_gives_back_on_failure(wallet):
    async def run():
        cog = cog_s.ShopCog(NS(wallet=wallet))
        cog.items.buy(1, 2, GOODS["summon_scroll"]), cog.items.buy(1, 2, GOODS["megaphone"])
        panel, it = cog_s.ItemPanel(cog, click()), click()
        spawn = it.client.get_cog.return_value.spawn = AsyncMock(side_effect=m.BattleError("已經有一隻怪物了"))
        await panel.use(it, GOODS["summon_scroll"])
        assert "已歸還" in it.edit_original_response.await_args.kwargs["embed"].description
        assert GOODS["summon_scroll"] in cog.items.owned(1, 2)
        spawn.side_effect = None
        await panel.use(it, GOODS["summon_scroll"])
        assert GOODS["summon_scroll"] not in cog.items.owned(1, 2)
        await panel.use(it, GOODS["megaphone"])
        modal = it.response.send_modal.await_args.args[0]
        answer = click()
        await modal.handler(answer, "大家好")
        assert answer.channel.send.await_args.kwargs["embed"].description == "大家好" and cog.items.owned(1, 2) == {}

    asyncio.run(run())


# ---------- 身份組 ----------
class Role:
    def __init__(self, id, name, position, managed=False, **permissions):
        self.id, self.name, self.position, self.managed = id, name, position, managed
        self.permissions, self.mention = discord.Permissions(**permissions), f"<@&{id}>"

    def is_default(self):
        return self.position == 0

    def __ge__(self, other):
        return self.position >= other.position


def guild(*roles, manage=True):
    return NS(
        roles=roles, get_role=lambda i: next((r for r in roles if r.id == i), None),
        me=NS(guild_permissions=NS(manage_roles=manage), top_role=Role(99, "機器人", 5)),
    )


def sell(role):
    return Good("rich", "富豪", "💎", 600, "role", "", None, role=role)


def test_find_role():
    rich = Role(123, "富豪", 2)
    assert cog_s.find_role(guild(rich), sell("富豪")) is rich is cog_s.find_role(guild(rich), sell("123"))
    for server, message in (
        (guild(), "沒有「富豪」"), (guild(Role(1, "富豪", 2, managed=True)), "沒有「富豪」"), (guild(Role(1, "富豪", 2, ban_members=True)), "管理權限"),
        (guild(Role(1, "富豪", 5)), "沒有權限"), (guild(rich, manage=False), "沒有權限"),
    ):
        with pytest.raises(s.ShopError, match=message):
            cog_s.find_role(server, sell("富豪"))


def test_buy_role(items):
    async def run():
        rich = Role(123, "富豪", 2)
        panel = cog_s.ShopPanel(items, click())
        panel.good = sell("富豪")
        it = click(guild=guild(rich))
        it.user.add_roles.side_effect = http_error()
        await panel.buy(it)
        assert "已退款" in panel.note and items.wallet.balance(1, 2) == START
        it.user.add_roles.side_effect = None
        await panel.buy(it)
        assert "獲得身份組" in panel.note and items.wallet.balance(1, 2) == START - 600
        it.user.roles = [rich]
        await panel.buy(it)
        assert "已經有" in it.response.send_message.await_args.args[0] and items.wallet.balance(1, 2) == START - 600
        assert items.wallet.refund_open_bets() == 0

    asyncio.run(run())


def test_shop_panel(items):
    async def run():
        panel = cog_s.ShopPanel(items, click())
        menu = panel.children[0]
        menu._values = ["wooden_sword"]
        it = click()
        await menu.callback(it)
        shown = it.response.edit_message.await_args.kwargs
        assert "木劍" in shown["embed"].title and len(shown["attachments"]) == 1
        await panel.buy(click())
        assert items.owned(1, 2) == {GOODS["wooden_sword"]: 30}

    asyncio.run(run())
