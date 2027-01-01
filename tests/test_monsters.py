import asyncio
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock

import discord
import pytest

from president_bot import hunters as h
from president_bot import monsters as m
from president_bot.catalog import catalog
from president_bot.cogs import monsters as cog_m
from president_bot.wallet import STARTING_BALANCE as START
from president_bot.wallet import InsufficientFunds, Wallet

JOBS, FOES = catalog().hunters, catalog().monsters


@pytest.fixture
def rules(monkeypatch):
    """傷害固定 10，不爆擊、不閃避，怪物攻擊固定為原本的 100%，而且打第一個人。"""
    monkeypatch.setattr(m, "rng", NS(randint=lambda a, b: (a + b) // 2, random=lambda: 0.99, choice=lambda x: x[0], choices=lambda x, w: x[:1]))
    w = Wallet(":memory:")
    yield m.Monsters(w, catalog())
    w.close()


def train(rules, user, job, level=6, skills=(1, 1, 1, 0)):
    rules.hunters.choose(1, user, JOBS[job])
    with rules.wallet.db:
        rules.hunters._gain(1, user, JOBS[job], h.level_exp(level))
        rules.hunters._save(1, user, JOBS[job], list(skills))


def fight(monster="trex", hp=None):
    return m.Fight(FOES[monster], hp or FOES[monster].hp, 10_000)


# ---------- 職業 ----------
def test_learning_and_reset(rules):
    hs = rules.hunters
    with pytest.raises(h.HunterError, match="還沒有職業"):
        hs.learn(1, 2, 0)
    hs.choose(1, 2, JOBS["swordsman"])
    with pytest.raises(h.HunterError, match="還沒有學"):
        hs.reset(1, 2)
    with pytest.raises(h.HunterError, match="要 3 級"):
        hs.learn(1, 2, 1)
    assert hs.learn(1, 2, 0)[1] == 1
    with pytest.raises(h.HunterError, match="沒有技能點"):
        hs.learn(1, 2, 0)
    train(rules, 2, "swordsman", 15, (5, 0, 0, 0))
    with pytest.raises(h.HunterError, match="滿級"):
        hs.learn(1, 2, 0)
    assert hs.current(1, 2).points == 10
    hs.choose(1, 2, JOBS["mage"])
    assert (hs.current(1, 2).level, hs.current(1, 2).points) == (1, 1)  # 每個職業分開
    hs.choose(1, 2, JOBS["swordsman"])
    assert hs.current(1, 2).level == h.MAX_LEVEL and hs.reset(1, 2) == 5 and hs.current(1, 2).points == 15
    assert rules.wallet.balance(1, 2) == START - h.RESET_PRICE
    hs.learn(1, 2, 0)
    with rules.wallet.db:
        rules.wallet._change(1, 2, -rules.wallet.balance(1, 2), "測試")
    with pytest.raises(InsufficientFunds):
        hs.reset(1, 2)
    assert hs.current(1, 2).skills == (1, 0, 0, 0)


# ---------- 技能 ----------
def test_attack_skills_weakness_and_cooldown(rules):
    train(rules, 2, "swordsman")
    f = fight()
    assert rules.attack(1, 2, f, 0) == 14  # 11 + 6 // 2
    with pytest.raises(m.BattleError, match="再行動"):
        rules.use_skill(1, 2, f, 0, 5)
    rules.use_skill(1, 2, f, 0, 10)
    assert f.damage[2] == 14 + 25
    with pytest.raises(m.BattleError, match="冷卻"):
        rules.use_skill(1, 2, f, 0, 20)
    rules.use_skill(1, 2, f, 2, 20)  # 12 × 3
    assert f.damage[2] == 39 + 36
    weak = fight("slime")
    assert rules.attack(1, 2, weak, 0) == 18 and "弱點" in weak.log[-1]


def test_skill_needs_class_and_learning(rules):
    f = fight()
    with pytest.raises(h.HunterError, match="還沒有職業"):
        rules.use_skill(1, 2, f, 0, 0)
    assert f.fighters == {}
    rules.attack(1, 2, f, 0)
    train(rules, 2, "mage", 1, (0, 0, 0, 0))
    with pytest.raises(m.BattleError, match="加入這場戰鬥時還沒有職業"):
        rules.use_skill(1, 2, f, 0, 10)
    with pytest.raises(m.BattleError, match="還沒學會"):
        rules.use_skill(1, 2, fight(), 0, 0)


def test_team_effects_give_credit(rules):
    train(rules, 2, "priest"), train(rules, 3, "swordsman")
    f = fight()
    rules.use_skill(1, 2, f, 2, 0)
    assert rules.attack(1, 3, f, 1) == 16 and f.credit == {3: 16, 2: 2}  # 14 × 1.15
    rules.use_skill(1, 3, f, 1, 11)
    assert f.effect("break", 12).power == 15
    rules.apply(f, "break", m.Effect(9, 5, 99), 12)
    assert f.effect("break", 12).user == 3 and f.effect("break", 50) is None


def test_poison_ticks_and_can_finish(rules):
    train(rules, 2, "assassin")
    f = fight("slime")
    rules.use_skill(1, 2, f, 0, 0)
    first = f.damage[2]
    assert rules.tick(f, 4) is False and rules.tick(f, 100)
    assert f.damage[2] == first + 4 * 4 and not f.poisons  # 14 的 35%，共 4 次
    f = fight("slime", 15)
    rules.use_skill(1, 2, f, 0, 0)
    f.hp = 1
    rules.tick(f, 5)
    assert f.over
    with pytest.raises(m.BattleError, match="不在了"):
        rules.attack(1, 2, f, 11)


# ---------- 怪物 ----------
def test_monster_attacks_charges_and_is_interrupted(rules):
    f = fight("ogre")
    assert rules.next_event(f) == float("inf")
    rules.attack(1, 2, f, 0)
    rules.tick(f, 15)
    assert f.fighters[2].hp == 78 and not f.charging
    rules.tick(f, 30)
    assert f.fighters[2].hp == 56 and f.charging
    rules.guard(1, 2, f, 31)
    rules.tick(f, 45)
    assert f.fighters[2].hp == 56 - 9 and not f.charging and "狼牙棒" in f.log[-1]  # 33 減少 70%
    f.charging = True
    train(rules, 3, "guardian")
    rules.use_skill(1, 3, f, 1, 46)
    assert not f.charging and f.next_attack == 61 and "打斷" in f.log[-1]
    f.charging = True
    assert "不會再被暈眩" in rules.stun(f, 3, 50) and f.charging


def test_idle_players_are_left_alone(rules):
    f = fight("ogre")
    rules.attack(1, 2, f, 0)
    rules.tick(f, 9_000)
    assert f.fighters[2].hp == 100 - 22 * 2 - 33 - 22 and f.fighters[2].up


def test_down_revive_and_heal(rules):
    f = fight()
    train(rules, 3, "priest")
    rules.attack(1, 2, f, 0)
    f.fighters[2].hp = 5
    rules.tick(f, 15)
    assert not f.fighters[2].up and "倒下" in f.log[-1]
    with pytest.raises(m.BattleError, match="你倒下了"):
        rules.attack(1, 2, f, 16)
    rules.use_skill(1, 3, f, 0, 16)
    assert f.fighters[2].hp == 41 and f.credit[3] == 41
    f.fighters[2].hp, f.fighters[3].hp, f.next_attack = 100, f.fighters[3].max_hp, 999
    with pytest.raises(m.BattleError, match="沒有受傷"):
        rules.use_skill(1, 3, f, 0, 40)
    f.fighters[2].hp, f.fighters[2].down_until = 0, 60
    rules.tick(f, 60)
    assert f.fighters[2].hp == 50


def test_tank_protects_and_earns(rules):
    train(rules, 3, "guardian")
    f = fight("ogre")
    rules.attack(1, 2, f, 0)
    rules.use_skill(1, 3, f, 0, 0)
    before = f.credit[3]
    rules.tick(f, 15)
    assert f.fighters[2].hp == 100 and f.fighters[3].hp == f.fighters[3].max_hp - 13 and f.credit[3] == before + 22
    rules.use_skill(1, 3, f, 2, 16)
    f.effects.pop("taunt")
    rules.tick(f, 30)
    assert f.fighters[2].hp == 100 - 16 and f.credit[3] == before + 22 + 6


def test_every_monster_skill(rules):
    for kind in ("ghost", "zombie", "trex"):
        f = fight(kind, 100)
        rules.attack(1, 2, f, 0)
        f.charging, hp = True, f.hp
        rules.tick(f, 15)
        assert f.fighters[2].hp < 100
        assert (f.ready[2] == 20) == (kind == "ghost") and (f.hp > hp) == (kind == "zombie")


def test_elite_and_reward(rules, monkeypatch):
    monkeypatch.setattr(m.rng, "random", lambda: 0.05)
    f = rules.start(0)
    assert f.elite and f.hp == f.max_hp == 240 and f.reward == 270 and f.until == 450 and f.name.startswith("精英")
    monkeypatch.setattr(m.rng, "random", lambda: 0.99)
    train(rules, 2, "swordsman", 1, (1, 0, 0, 0))
    rules.attack(1, 2, f, 0), rules.attack(1, 3, f, 0)
    f.credit = {2: 200, 3: 100}
    for _ in range(2):
        assert rules.reward(1, f) == {2: 180, 3: 90}
    assert f.raised == {2: 2} and rules.hunters.current(1, 2).exp == 48 and rules.hunters.current(1, 3) is None


# ---------- Discord ----------
def click(user=2):
    it = NS(guild_id=1, user=NS(id=user, display_name="小明", mention=f"<@{user}>"), response=AsyncMock(), edit_original_response=AsyncMock())
    return it


def said(it):
    return it.response.send_message.await_args.args[0]


def test_descriptions_fit():
    for job in JOBS.values():
        for skill in job.skills:
            assert all(len(cog_m.describe(skill, n)) <= 100 for n in (1, 5))


def test_class_panel(rules):
    async def run():
        it = click()
        cog = NS(rules=rules)
        await cog_m.MonsterCog.job.callback(cog, it)
        panel = it.response.send_message.await_args.kwargs["view"]
        assert len(panel.children) == 1 and "劍士" in panel.embed().description
        await panel.perform(click(), lambda: panel.choose("mage"))
        assert [o.value for o in panel.children[1].options] == ["0", "3"]  # 其他技能還沒解鎖
        await panel.perform(click(), lambda: panel.learn("0"))
        assert rules.hunters.current(1, 2).skills == (1, 0, 0, 0)
        reset = panel.children[-1]
        assert isinstance(reset, discord.ui.Button) and "重置" in reset.label
        await reset.callback(click())
        assert rules.hunters.current(1, 2).skills[0] == 1
        await panel.children[-1].callback(click())
        assert rules.hunters.current(1, 2).skills[0] == 0

    asyncio.run(run())


def test_battle_buttons_and_counterattack(rules, monkeypatch):
    monkeypatch.setattr(cog_m.Battle, "REFRESH_SECONDS", 0)
    monkeypatch.setattr(m, "MONSTER_SECONDS", 0.05)
    train(rules, 2, "priest")

    async def run():
        battle = cog_m.Battle(rules, 1, fight("trex"))
        battle.fight.until = 10**11
        battle.message = NS(edit=AsyncMock())
        task = asyncio.create_task(battle.run())
        before, nobody = click(), click(3)
        await battle.status.callback(before), await battle.status.callback(nobody)
        assert "還沒有參加" in said(before) and "可以用" in said(before) and "沒有職業" in said(nobody)
        await battle.first.callback(no := click())
        assert "沒有受傷" in said(no)
        await battle.second.callback(click())
        await battle.guard.callback(click(3))
        await asyncio.sleep(0.2)
        assert min(f.hp / f.max_hp for f in battle.fight.fighters.values()) < 1  # 沒有人按按鈕，怪物也會反擊
        assert battle.message.edit.await_count >= 3
        await battle.status.callback(after := click())
        assert "還要" in said(after)
        battle.fight.charging = True
        for i in range(4, 40):
            battle.fight.fighters[i] = m.Fighter(None, 100, 0, down_until=10**10)
        text = battle.embed().description
        assert "正在準備" in text and "還有" in text and len(text) <= 4_096
        battle.fight.hp = 0
        battle.changed.set()
        await asyncio.wait_for(task, 2)
        assert "擊倒" in battle.message.edit.await_args.kwargs["embed"].title

    asyncio.run(run())
