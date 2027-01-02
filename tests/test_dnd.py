import asyncio
import random
import re
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, MagicMock

import discord
import pytest

from president_bot.catalog import example
from president_bot.catalog import CatalogError
from president_bot.cogs import dnd as cog_dnd
from president_bot.dnd import adventure as adv
from president_bot.dnd import content, dice
from president_bot.dnd.character import GEAR_PRICES, MAX_LEVEL, Character, CharacterError, Characters, level_exp
from president_bot.wallet import STARTING_BALANCE as START
from president_bot.wallet import UserError, Wallet

W = content.world()
CAVE, LAIR = W.dungeons["goblin_cave"], W.dungeons["dragon_lair"]


@pytest.fixture(autouse=True)
def seeded(monkeypatch):
    rng = random.Random(7)
    for module in (dice, adv):
        monkeypatch.setattr(module, "rng", rng)


@pytest.fixture
def wallet():
    w = Wallet(":memory:")
    yield w
    w.close()


def sheet(job="fighter", level=1, **kw):
    return Character(W.races["human"], W.jobs[job], Characters.assign([16, 14, 13, 12, 11, 9], W.races["human"], W.jobs[job]), level_exp(level), **kw)


def dies(monkeypatch, *values):
    """指定接下來的 d20。"""
    it = iter(values)
    monkeypatch.setattr(adv, "d20", lambda advantage=0: next(it))


# ---------- 擲骰 ----------
def test_roll():
    assert dice.roll("5").total == 5 and dice.roll("10 - 3 + 2").total == 9
    for _ in range(50):
        assert 5 <= dice.roll("2D6+3").total <= 15 and 1 <= dice.roll("d20").natural <= 20
        assert 3 <= dice.roll("4d6kh3").total <= 18 and 1 <= dice.roll("2d20kl1").total <= 20
    r = dice.roll("d20+4")
    assert r.total == r.natural + 4 and dice.roll("2d20").natural is None and dice.roll("d20+d6").natural is None
    for bad in ("", "abc", "2d", "101d6", "1d1001", "0d6", "d0", "2d6kh3", "2d6++3", "60d6+60d6", "+".join("1" * 11), "1d6;1"):
        with pytest.raises(dice.DiceError):
            dice.roll(bad)


def test_advantage(monkeypatch):
    monkeypatch.setattr(dice, "d", lambda _, it=iter([3, 15, 15, 3, 9]): next(it))
    assert (dice.d20(1), dice.d20(-1), dice.d20()) == (15, 3, 9)


# ---------- 角色 ----------
def test_level_and_numbers():
    c = sheet()
    assert (c.level, c.mod("力量"), c.attack, c.max_hp, c.ac, c.tier, c.skill_uses) == (1, 3, 5, 12, 16, 1, 2)
    assert c.check("力量") == 5 and c.check("智力") == 0
    high = sheet(level=12, weapon=3, armor=3)
    assert (high.level, high.mod("力量"), high.proficiency, high.attack, high.ac, high.tier) == (12, 5, 4, 12, 19, 3)
    assert sheet("wizard").ac == 12 + sheet("wizard").mod("敏捷")


def test_create_and_retire(wallet):
    cs = Characters(wallet, W)
    elf, mage = W.races["elf"], W.jobs["wizard"]
    with pytest.raises(CharacterError, match="先擲"):
        cs.create(1, 2, elf, mage)
    for _ in range(3):
        rolled = cs.roll(1, 2)
        assert len(rolled) == 6 and all(3 <= x <= 18 for x in rolled) and rolled == sorted(rolled, reverse=True)
    with pytest.raises(CharacterError, match="最多"):
        cs.roll(1, 2)
    made = cs.create(1, 2, elf, mage)
    assert made.scores["智力"] == rolled[0] + 1 and cs.get(1, 2) == made and cs.get(9, 2) is None
    with pytest.raises(CharacterError, match="還沒有角色"):
        cs.need(1, 3)
    cs.retire(1, 2)
    assert cs.get(1, 2) is None and cs.draft(1, 2) == (0, [])


def test_gear_potions_and_reward(wallet):
    cs = Characters(wallet, W)
    cs.roll(1, 2), cs.create(1, 2, W.races["human"], W.jobs["fighter"])
    with pytest.raises(UserError):
        cs.upgrade(1, 2, "weapon")
    assert cs.get(1, 2).weapon == 0 and wallet.balance(1, 2) == START
    with wallet.db:
        wallet._change(1, 2, 100_000, "測試")
    assert [cs.upgrade(1, 2, "weapon") for _ in GEAR_PRICES] == [1, 2, 3]
    with pytest.raises(CharacterError, match="最高"):
        cs.upgrade(1, 2, "weapon")
    for _ in range(5):
        cs.buy_potion(1, 2)
    with pytest.raises(CharacterError, match="5 瓶"):
        cs.buy_potion(1, 2)
    assert wallet.balance(1, 2) == START + 100_000 - sum(GEAR_PRICES) - 500
    assert all(cs.drink(1, 2) for _ in range(5)) and not cs.drink(1, 2)
    before = wallet.balance(1, 2)
    assert cs.reward(1, {2: (300, 100), 3: (50, 10)}, True) == {2: 2}
    assert wallet.balance(1, 2) == before + 300 and wallet.balance(1, 3) == START + 50 and cs.get(1, 3) is None
    assert cs.get(1, 2).wins == 1
    cs.reward(1, {2: (0, 10**6)}, False)
    assert cs.get(1, 2).level == MAX_LEVEL and cs.get(1, 2).wins == 1


# ---------- 冒險 ----------
def auto(a):
    for _ in range(3_000):
        if a.state == "event":
            a.attempt(a.standing[0].user, 0)
        elif a.state == "fight":
            a.act(a.current.user, a.suggest()) if isinstance(a.current, adv.Hero) else a.foe_turn()
        else:
            return a
        assert all(0 <= h.hp <= h.sheet.max_hp for h in a.heroes.values()) and all(0 <= e.hp <= e.max_hp for e in a.enemies)
    raise AssertionError("沒有結束")


@pytest.mark.parametrize("job", W.jobs)
def test_every_class_can_finish(job):
    a = auto(adv.Adventure(W, CAVE, [adv.Hero(i, sheet(job, 8), 2) for i in (1, 2, 3)]))
    assert a.state == "won" and a.prizes()[1][0] >= 300
    lost = auto(adv.Adventure(W, LAIR, [adv.Hero(1, sheet(job), 0)]))
    assert lost.state == "lost" and lost.prizes()[1][0] == 0 and lost.prizes()[1][1] < LAIR.exp


def fight(monkeypatch, *heroes):
    """直接進入戰鬥，英雄依序先行動。"""
    dies(monkeypatch, *[19] * 20)
    a = adv.Adventure(W, CAVE, list(heroes))
    a.room = 0
    a.enter()
    a.order = list(heroes) + a.enemies
    a.turn = 0
    return a


def test_event_rules(monkeypatch):
    a = adv.Adventure(W, CAVE, [adv.Hero(1, sheet(), 0)])
    a.events = [next(e for e in W.events if e.reward == "gold")] * 2
    dies(monkeypatch, 20, *[10] * 20)
    assert a.attempt(1, 0) and a.gold == 125 and a.state == "fight"
    b = adv.Adventure(W, CAVE, [hero := adv.Hero(1, sheet(), 0)])
    hero.hp = 1
    dies(monkeypatch, 1, *[10] * 20)
    assert not b.attempt(1, 0) and hero.hp == 1  # 事件不會讓人倒下


def test_natural_rolls_and_guard(monkeypatch):
    hero = adv.Hero(1, sheet(), 0)
    a = fight(monkeypatch, hero)
    foe = a.enemies[0]
    dies(monkeypatch, 1, 20)
    assert "落空" in a.strike(hero, foe) and "爆擊" in a.strike(hero, foe)
    with pytest.raises(ValueError):
        a.act(2, "attack")
    with pytest.raises(ValueError):
        a.foe_turn()
    a.act(1, "guard")
    assert hero.guard and isinstance(a.current, adv.Enemy)
    seen = []
    monkeypatch.setattr(adv, "d20", lambda advantage=0: seen.append(advantage) or 1)
    while isinstance(a.current, adv.Enemy):
        a.foe_turn()
    assert set(seen) == {-1} and not hero.guard


def test_death_saves_and_healer(monkeypatch):
    fighter, cleric = adv.Hero(1, sheet(), 0), adv.Hero(2, sheet("cleric"), 0)
    a = fight(monkeypatch, fighter, cleric)
    fighter.hp = 0
    dies(monkeypatch, 5, 1)
    a.death_save(fighter), a.death_save(fighter)
    assert fighter.dead and "抬出" in a.log[-1]
    fighter.dead, fighter.fails = False, 0
    dies(monkeypatch, 20)
    a.death_save(fighter)
    assert fighter.hp == 1
    fighter.hp, a.turn = 0, 1
    a.act(2, "skill")
    assert fighter.up and cleric.uses == 1 and "站了起來" in a.log[-1]


def test_dead_hero_gets_half():
    a = adv.Adventure(W, CAVE, [adv.Hero(1, sheet(), 0), dead := adv.Hero(2, sheet(), 0)])
    a.state, dead.dead = "won", True
    assert a.prizes() == {1: (300, 100), 2: (150, 50)}


# ---------- 清單 ----------
@pytest.mark.parametrize("old,new,message", [
    ('boss = "goblin_king"', 'boss = "nobody"', "哥布林洞穴.*boss"), ('reward = "gold"', 'reward = "car"', "reward"), ('dice = "1d10"', 'dice = "很多"', "戰士.*dice"),
    ('main = "力量"', 'main = "錢"', "戰士.*main"), ('skill_type = "double"', 'skill_type = "fly"', "skill_type"), ('id = "wolf"', 'id = "goblin"', "惡狼.*重複"),
    ('order = ["力量", ', 'order = ["敏捷", ', "order"), ('ability = "感知"', 'ability = "運氣"', "選項.*ability"), ("rooms = 4", "rooms = 40", "rooms"), ("bonus = {", "bonus = [] #", "bonus"),
])
def test_mistakes_are_explained(tmp_path, old, new, message):
    texts = {name: example(content.CONTENT / name).read_text() for name in content.FILES}
    target = next(name for name, text in texts.items() if old in text)
    for name, text in texts.items():
        (tmp_path / name).write_text(text.replace(old, new, 1) if name == target else text)
    with pytest.raises(CatalogError, match=rf"(?s){target}.*{message}"):
        content.load_world(tmp_path)


def test_events_fit_buttons():
    assert all(len(o.text) <= 75 for e in W.events for o in e.options)
    assert all(f.image and f.image.stat().st_size < 1_000_000 for f in W.foes.values())
    used = {f.image.name for f in W.foes.values()}
    assert used == {p.name for p in (content.CONTENT / "images/dnd").iterdir()}


# ---------- Discord ----------
def click(user=1):
    message = NS(edit=AsyncMock())
    client = NS(get_partial_messageable=lambda _: NS(get_partial_message=lambda _: message))
    return NS(guild_id=1, channel_id=7, user=NS(id=user, display_name=f"U{user}", mention=f"<@{user}>"), response=AsyncMock(),
              edit_original_response=AsyncMock(), original_response=AsyncMock(return_value=NS(id=5)), client=client, message=message)


def said(it):
    return it.response.send_message.await_args.args[0]


@pytest.fixture
def cog(wallet, monkeypatch):
    monkeypatch.setattr(cog_dnd, "pause", AsyncMock())
    monkeypatch.setattr(cog_dnd.Expedition, "LOBBY_SECONDS", 0.05)
    monkeypatch.setattr(cog_dnd.Expedition, "TURN_SECONDS", 0.01)
    monkeypatch.setattr(cog_dnd.Expedition, "IDLE_SECONDS", 0.0)
    return cog_dnd.DndCog(MagicMock(wallet=wallet))


def recruit(cog, *users, exp=0):
    for user in users:
        cog.characters.roll(1, user)
        cog.characters.create(1, user, W.races["human"], W.jobs["fighter"])
    with cog.characters.db:
        cog.characters.db.execute("UPDATE dnd_characters SET exp = ?", (exp,))


def last_embed(it):
    return it.message.edit.await_args.kwargs["embed"]


def test_panel(cog, wallet):
    async def run():
        it = click()
        await cog.character.callback(cog, it)
        panel = it.response.send_message.await_args.kwargs["view"]
        press = lambda word: next(b for b in panel.children if isinstance(b, discord.ui.Button) and word in b.label)
        assert not any("建立" in getattr(b, "label", "") for b in panel.children if isinstance(b, discord.ui.Button))
        panel.pick_race("elf")
        panel.pick_job("rogue")
        await press("擲屬性").callback(click())
        await press("建立").callback(click())
        assert cog.characters.get(1, 1).job.name == "盜賊"
        await press("藥水").callback(click())
        assert wallet.balance(1, 1) == START - 100
        poor = click()
        await press("武器").callback(poor)
        poor.response.send_message.assert_awaited_once()
        await press("退休").callback(click())
        assert cog.characters.get(1, 1) and "再按一次" in panel.embed().description
        await press("藥水").callback(click())
        assert not panel.leaving  # 做了別的事就要重新確認
        await press("退休").callback(click())
        await press("確定").callback(click())
        assert cog.characters.get(1, 1) is None
        other = click(2)
        assert not await panel.interaction_check(other)

    asyncio.run(run())


def test_full_adventure(cog, wallet):
    recruit(cog, 1, 2, exp=level_exp(8))

    async def run():
        it = click()
        task = asyncio.create_task(cog.adventure.callback(cog, it, "goblin_cave"))
        await asyncio.sleep(0.01)
        view = it.response.send_message.await_args.kwargs["view"]
        busy, stranger, joined = click(3), click(3), click(2)
        await cog.adventure.callback(cog, busy, "goblin_cave")
        assert "已經有一場" in said(busy)
        await view.press_join(stranger)
        assert "還沒有角色" in said(stranger)
        await view.press_join(joined)
        await view.press_start(no := click(2))
        assert "隊長" in said(no) and view.party == [1, 2]
        await view.press_start(click(1))
        await asyncio.wait_for(task, 20)
        assert "通關" in last_embed(it).description and it.message.edit.await_args.kwargs["view"] is None
        assert all(len(c.kwargs["embed"].description) <= 4_096 for c in it.message.edit.await_args_list)
        assert any(c.kwargs.get("attachments") for c in it.message.edit.await_args_list)
        assert wallet.balance(1, 1) >= START + 300 and wallet.balance(1, 2) >= START + 300 and not cog.running
        with pytest.raises(UserError, match="休息"):
            await cog.adventure.callback(cog, click(), "goblin_cave")

    asyncio.run(run())


def test_cancel_and_deleted_message(cog, wallet):
    recruit(cog, 1)

    async def run():
        it = click()
        task = asyncio.create_task(cog.adventure.callback(cog, it, "goblin_cave"))
        await asyncio.sleep(0.01)
        await it.response.send_message.await_args.kwargs["view"].press_cancel(click())
        await asyncio.wait_for(task, 1)
        assert "取消" in last_embed(it).description and cog.town.ready_at(1, 1, "地下城") == 0
        it = click()
        it.message.edit.side_effect = discord.NotFound(NS(status=404, reason=""), "gone")
        await asyncio.wait_for(cog.adventure.callback(cog, it, "goblin_cave"), 1)
        assert not cog.running and wallet.balance(1, 1) == START

    asyncio.run(run())


def test_buttons_during_fight(cog, monkeypatch):
    recruit(cog, 1, 2)
    cog.characters.buy_potion(1, 1)
    monkeypatch.setattr(cog_dnd.Expedition, "TURN_SECONDS", 5)

    async def run():
        it = click()
        view = cog_dnd.Expedition(cog.characters, cog.town, it, CAVE)
        view.party, view.message = [1, 2], it.message
        heroes = view.heroes()
        view.adventure = a = fight(monkeypatch, *heroes)
        heroes[0].hp = 1
        task = asyncio.create_task(view.do_turn(heroes[0]))
        await asyncio.sleep(0.01)
        potion = next(b for b in view.children if isinstance(b, discord.ui.Button) and "藥水" in b.label)
        wrong, outsider, late = click(2), click(9), click(1)
        await potion.callback(wrong), await potion.callback(outsider)
        assert "還沒輪到" in said(wrong) and "不是這次" in said(outsider)
        await potion.callback(click(1))
        await asyncio.wait_for(task, 1)
        assert heroes[0].hp > 1 and cog.characters.get(1, 1).potions == 0 and a.current is heroes[1]
        await potion.callback(late)
        assert "太晚" in said(late)

    asyncio.run(run())


def test_dice_command(cog):
    async def run():
        for args in (("d20",), ("2d6+3",), ("d20+5", 1, "說服守衛"), ("d20-2", -1), ("100d1000",)):
            it = click()
            await cog.dice.callback(cog, it, *args)
            embed = it.response.send_message.await_args.kwargs["embed"]
            assert re.search(r"擲出 \*\*-?[\d,]+\*\*", embed.description) and len(embed.description) < 4_096
        with pytest.raises(UserError, match="d20"):
            await cog.dice.callback(cog, click(), "2d6", 1)

    asyncio.run(run())
