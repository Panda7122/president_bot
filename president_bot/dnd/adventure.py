"""地下城冒險的進行，不依賴 Discord。"""

from dataclasses import dataclass

from ..games.casino import rng
from .character import Character
from .content import Choice, Dungeon, Event, Foe, World
from .dice import d, d20, roll

REST_PERCENT = 30  # 每場戰鬥後恢復的生命
POTION_PERCENT = 40
GOLD_BONUS = 25
LOSE_EXP_PERCENT = 25


@dataclass
class Hero:
    user: int
    sheet: Character
    potions: int
    hp: int = 0
    uses: int = 0
    guard: bool = False  # 防禦中，敵人攻擊有劣勢
    rage: bool = False
    saves: int = 0  # 死亡豁免成功次數
    fails: int = 0
    dead: bool = False  # 這次冒險不能再參與

    def __post_init__(self):
        self.hp, self.uses = self.sheet.max_hp, self.sheet.skill_uses

    @property
    def up(self) -> bool:
        return self.hp > 0

    def heal(self, amount: int) -> int:
        """恢復生命，倒下時會站起來。回傳實際恢復的量。"""
        before = self.hp
        self.hp = min(self.sheet.max_hp, self.hp + max(1, amount))
        self.saves = self.fails = 0
        return self.hp - before

    def hurt(self, amount: int) -> int:
        amount = max(1, amount * 7 // 10 if self.rage else amount)
        self.hp = max(0, self.hp - amount)
        if not self.up:
            self.guard = self.rage = False
        return amount


@dataclass
class Enemy:
    kind: Foe
    name: str
    max_hp: int
    hp: int
    attacks: int = 1


class Adventure:
    """state 依序為 event、fight，最後是 won 或 lost。

    事件：任何站著的隊員呼叫 attempt()。戰鬥：current 是英雄時呼叫 act()，是敵人時呼叫 foe_turn()。
    """

    def __init__(self, world: World, dungeon: Dungeon, heroes: list[Hero]):
        self.dungeon, self.heroes = dungeon, {h.user: h for h in heroes}
        fights = dungeon.rooms // 2
        self.plan = ["fight" if i % 2 else "event" for i in range(dungeon.rooms)] + ["boss"]
        self.events = rng.sample(world.events, min(len(world.events), dungeon.rooms - fights))
        self.room = -1
        self.state = ""
        self.gold = 100  # 獎金倍率（%）
        self.blessed = self.inspired = False
        self.enemies: list[Enemy] = []
        self.order: list[Hero | Enemy] = []
        self.turn = 0
        self.log: list[str] = []
        self.enter()

    # ---------- 房間 ----------
    @property
    def event(self) -> Event:
        return self.events[(self.room // 2) % len(self.events)]

    @property
    def standing(self) -> list[Hero]:
        return [h for h in self.heroes.values() if h.up]

    def say(self, text: str) -> None:
        self.log.append(text)

    def enter(self) -> None:
        self.room += 1
        kind = self.plan[self.room]
        self.state = "event" if kind == "event" else "fight"
        if self.state == "fight":
            self.begin_fight(kind == "boss")

    def check(self, hero: Hero, choice: Choice) -> tuple[int, int]:
        """(加值, 難度)。"""
        return hero.sheet.check(choice.ability), choice.dc + self.dungeon.dc

    def attempt(self, user: int, index: int) -> bool:
        hero, choice = self.heroes[user], self.event.options[index]
        bonus, dc = self.check(hero, choice)
        die = d20()
        passed = die == 20 or (die != 1 and die + bonus >= dc)
        self.say(f"🎲 <@{user}> {choice.text}：d20 擲出 **{die}** {bonus:+d} = {die + bonus}，難度 {dc}，{'成功' if passed else '失敗'}")
        if passed:
            self.say(f"✅ {choice.win}{self.prize(self.event.reward)}")
        else:
            lost = hero.hurt(roll(self.dungeon.hurt).total)
            hero.hp = max(1, hero.hp)  # 事件不會讓人倒下
            self.say(f"❌ {choice.lose}（受到 {lost} 點傷害）")
        self.enter()
        return passed

    def prize(self, reward: str) -> str:
        if reward == "gold":
            self.gold += GOLD_BONUS
            return f"（💰 獎金 +{GOLD_BONUS}%）"
        if reward == "heal":
            for h in self.heroes.values():
                if not h.dead:
                    h.heal(h.sheet.max_hp * REST_PERCENT // 100)
            return f"（💚 全隊恢復 {REST_PERCENT}% 生命）"
        self.blessed = True
        return "（🌟 下一場戰鬥全隊攻擊有優勢）"

    # ---------- 戰鬥 ----------
    def begin_fight(self, boss: bool) -> None:
        size = sum(not h.dead for h in self.heroes.values())
        if boss:
            kind = self.dungeon.boss
            hp = kind.hp * (3 + 5 * size) // 10
            self.enemies = [Enemy(kind, kind.name, hp, hp, attacks=(size + 1) // 2)]
        else:
            points, kinds = max(1, round(self.dungeon.budget * size)), []
            while points > 0 and len(kinds) < 8:
                pool = [m for m in self.dungeon.monsters if m.points <= points]
                if not pool:
                    break
                kinds.append(rng.choice(pool))
                points -= kinds[-1].points
            kinds = kinds or [min(self.dungeon.monsters, key=lambda m: m.points)]
            self.enemies = [
                Enemy(k, k.name + (chr(65 + kinds[:i].count(k)) if kinds.count(k) > 1 else ""), k.hp, k.hp) for i, k in enumerate(kinds)
            ]
        self.inspired = False
        start = [(d20() + h.sheet.mod("敏捷"), 1, h) for h in self.heroes.values() if not h.dead] + [(d20() + e.kind.save, 0, e) for e in self.enemies]
        self.order = [x[2] for x in sorted(start, key=lambda x: x[:2], reverse=True)]
        self.turn = 0
        self.say(f"⚔️ {'首領' if boss else ''}{'、'.join(f'{e.kind.emoji} {e.name}' for e in self.enemies)}出現了！")
        if isinstance(self.current, Hero):
            self.current.guard = False

    @property
    def current(self) -> Hero | Enemy:
        return self.order[self.turn]

    @property
    def targets(self) -> list[Enemy]:
        return [e for e in self.enemies if e.hp > 0]

    def advance(self) -> None:
        """輪到下一個還能行動的人，或結束戰鬥。"""
        if not self.targets:
            self.win_fight()
            return
        if not self.standing:
            self.state = "lost"
            self.say("💀 全隊倒下了……")
            return
        while True:
            self.turn = (self.turn + 1) % len(self.order)
            actor = self.current
            if isinstance(actor, Enemy) and actor.hp > 0:
                return
            if isinstance(actor, Hero) and not actor.dead:
                if actor.up:
                    actor.guard = False
                    return
                self.death_save(actor)
                if actor.up:
                    return

    def win_fight(self) -> None:
        self.blessed = False
        if self.plan[self.room] == "boss":
            self.state = "won"
            self.say(f"🏆 打倒了{self.dungeon.boss.emoji} {self.dungeon.boss.name}！")
            return
        for h in self.heroes.values():
            h.guard = h.rage = False
            if not h.dead:
                h.heal(h.sheet.max_hp * REST_PERCENT // 100)
        self.say(f"🎉 戰鬥勝利，全隊休息並恢復 {REST_PERCENT}% 生命")
        self.enter()

    def death_save(self, hero: Hero) -> None:
        if hero.saves >= 3:
            return
        die = d20()
        if die == 20:
            hero.heal(1)
            self.say(f"🌟 <@{hero.user}> 死亡豁免擲出 20，奇蹟般地站起來了！")
            return
        if die >= 10:
            hero.saves += 1
        else:
            hero.fails += 2 if die == 1 else 1
        self.say(f"🎲 <@{hero.user}> 死亡豁免 {die}（成功 {hero.saves}、失敗 {min(3, hero.fails)}）" + ("，傷勢穩定了" if hero.saves >= 3 else ""))
        if hero.fails >= 3:
            hero.dead = True
            self.say(f"🪦 <@{hero.user}> 傷重，被抬出了地下城")

    def strike(self, hero: Hero, enemy: Enemy, advantage: int = 0, extra: str = "") -> str:
        """一次攻擊，回傳結果文字。"""
        sheet = hero.sheet
        die = d20(advantage + self.blessed)
        bonus = sheet.attack + (d(4) if self.inspired else 0)
        text = f"{enemy.name}：{die}{bonus:+d}={die + bonus} 對護甲 {enemy.kind.armor}，"
        if die == 1 or (die != 20 and die + bonus < enemy.kind.armor):
            return text + "落空"
        times = sheet.tier * (2 if die == 20 else 1)
        damage = sum(roll(sheet.job.dice).total for _ in range(times)) + sheet.mod(sheet.job.main) + sheet.weapon + (1 + sheet.tier if hero.rage else 0)
        if extra:
            damage += sum(roll(extra).total for _ in range(times))
        return text + ("💥 爆擊！" if die == 20 else "命中，") + self.damage(enemy, max(1, damage))

    def damage(self, enemy: Enemy, amount: int) -> str:
        enemy.hp = max(0, enemy.hp - amount)
        return f"{amount} 傷害" + ("，擊倒！" if not enemy.hp else "")

    def pick(self, target: int | None) -> Enemy:
        """指定的目標還活著就用它，否則選血量最低的。"""
        if target is not None and 0 <= target < len(self.enemies) and self.enemies[target].hp > 0:
            return self.enemies[target]
        return min(self.targets, key=lambda e: e.hp)

    def act(self, user: int, action: str, target: int | None = None) -> None:
        """action 為 attack、skill、potion 或 guard。藥水由呼叫的人先從存檔扣除。"""
        hero = self.current
        if not isinstance(hero, Hero) or hero.user != user:
            raise ValueError("還沒輪到這位隊員")
        who = f"{hero.sheet.job.emoji} <@{user}>"
        if action == "skill" and hero.uses > 0:
            hero.uses -= 1
            self.skill(hero, who, target)
        elif action == "potion" and hero.potions > 0:
            hero.potions -= 1
            self.say(f"{who} 喝下藥水，恢復 {hero.heal(hero.sheet.max_hp * POTION_PERCENT // 100)} 點生命")
        elif action == "guard":
            hero.guard = True
            self.say(f"{who} 採取守勢")
        else:
            self.say(f"{who} {hero.sheet.job.weapon} → {self.strike(hero, self.pick(target))}")
        self.advance()

    def skill(self, hero: Hero, who: str, target: int | None) -> None:
        sheet, job = hero.sheet, hero.sheet.job
        head = f"{who} **{job.skill}**"
        if job.skill_type == "double":
            for _ in range(2):
                if self.targets:
                    self.say(f"{head} → {self.strike(hero, self.pick(target))}")
        elif job.skill_type == "sneak":
            self.say(f"{head} → {self.strike(hero, self.pick(target), 1, job.skill_dice)}")
        elif job.skill_type == "volley":
            self.say(f"{head} → " + "；".join(self.strike(hero, e) for e in self.targets))
        elif job.skill_type == "blast":
            dc = 8 + sheet.attack
            amount = sum(roll(job.skill_dice).total for _ in range(sheet.tier)) + sheet.mod(job.main)
            self.say(f"{head} → " + "；".join(
                f"{e.name} {self.damage(e, amount // 2 if d20() + e.kind.save >= dc else amount)}" for e in self.targets
            ))
        elif job.skill_type == "heal":
            friend = min((h for h in self.heroes.values() if not h.dead), key=lambda h: h.hp / h.sheet.max_hp)
            amount = sum(roll(job.skill_dice).total for _ in range(sheet.tier)) + sheet.mod(job.main)
            fallen = not friend.up
            self.say(f"{head} → <@{friend.user}> 恢復 {friend.heal(amount)} 點生命" + ("，重新站了起來！" if fallen else ""))
        elif job.skill_type == "rage":
            hero.rage = True
            self.say(f"{head}！傷害增加，受到的傷害減少三成")
            self.say(f"{who} {job.weapon} → {self.strike(hero, self.pick(target))}")
        else:
            self.inspired = True
            self.say(f"{head}！全隊攻擊時多加 1d4")
            self.say(f"{who} {job.weapon} → {self.strike(hero, self.pick(target))}")

    def foe_turn(self) -> None:
        enemy = self.current
        if not isinstance(enemy, Enemy):
            raise ValueError("還沒輪到敵人")
        for _ in range(enemy.attacks):
            if not self.standing:
                break
            hero = rng.choice(self.standing)
            die, kind = d20(-1 if hero.guard else 0), enemy.kind
            text = f"{kind.emoji} {enemy.name} 攻擊 <@{hero.user}>：{die}{kind.attack:+d}={die + kind.attack} 對護甲 {hero.sheet.ac}，"
            if die == 1 or (die != 20 and die + kind.attack < hero.sheet.ac):
                self.say(text + "落空")
                continue
            amount = hero.hurt(sum(roll(kind.dice).total for _ in range(2 if die == 20 else 1)))
            self.say(text + ("💥 爆擊！" if die == 20 else "") + f"{amount} 傷害" + ("" if hero.up else "，倒下了！"))
        self.advance()

    def suggest(self) -> str:
        """逾時代打的動作。"""
        hero = self.current
        kind, hurt = hero.sheet.job.skill_type, [h for h in self.heroes.values() if not h.dead and h.hp * 2 < h.sheet.max_hp]
        if hero.potions and hero.hp * 3 < hero.sheet.max_hp:
            return "potion"
        boss = self.plan[self.room] == "boss"
        useful = {"heal": bool(hurt), "rage": not hero.rage and boss, "inspire": not self.inspired and boss, "blast": boss or len(self.targets) > 1, "volley": len(self.targets) > 1}
        return "skill" if hero.uses and useful.get(kind, boss or hero.uses > 1) else "attack"

    # ---------- 結算 ----------
    def prizes(self) -> dict[int, tuple[int, int]]:
        """每個人的 (錢, 經驗)。中途被抬走的人減半；失敗時只有少許經驗。"""
        if self.state != "won":
            share = (self.room * 100 // len(self.plan)) * LOSE_EXP_PERCENT // 100
            return {u: (0, self.dungeon.exp * share // 100) for u in self.heroes}
        gold = self.dungeon.gold * self.gold // 100
        return {u: (gold // 2, self.dungeon.exp // 2) if h.dead else (gold, self.dungeon.exp) for u, h in self.heroes.items()}
