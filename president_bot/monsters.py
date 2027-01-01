"""打怪的規則：攻擊、技能、怪物反擊與獎金。"""

from dataclasses import dataclass, field

from .abilities import Abilities
from .catalog import Catalog, Monster, Skill
from .games.casino import rng
from .hunters import Hunter, Hunters
from .pets import Pets
from .shop import Items
from .wallet import UserError, Wallet

COOLDOWN = 10
DAMAGE = (8, 12)
CRITICAL = 0.1
MAX_PET_BONUS = 10
WEAK_BONUS = 30
PLAIN_HP = 100  # 沒有職業的人
MONSTER_SECONDS = 15  # 怪物每隔幾秒攻擊
SKILL_EVERY = 3  # 每幾次攻擊放一次大招
SKILL_PERCENT = {"smash": 150, "stun": 90, "heal": 90}
SKILL_HEAL = 8  # 怪物恢復的血量（%）
STUN_GAP = 30  # 怪物被暈眩後，這段時間不會再被暈眩
ACTIVE_SECONDS = 60  # 這段時間沒有行動的人不會被攻擊
DOWN_SECONDS = 30
GUARD_PERCENT = 70
POISON_SECONDS = 5
ELITE_CHANCE = 0.1
ELITE_HP, ELITE_REWARD, ELITE_ATTACK, ELITE_MINUTES = 200, 180, 130, 150
LOG_LINES = 7


class BattleError(UserError):
    pass


@dataclass
class Fighter:
    """一個參加者在這場戰鬥的狀態。職業與技能以加入時為準。"""

    hunter: Hunter | None
    max_hp: int
    hp: int
    acted: float = 0
    down_until: float = 0
    guard: bool = False
    ready: dict[int, float] = field(default_factory=dict)  # 各技能的冷卻

    @property
    def up(self) -> bool:
        return self.hp > 0


@dataclass
class Effect:
    """持續一段時間的效果。"""

    user: int
    power: int
    until: float
    next: float = 0  # 中毒下次發作的時間


@dataclass
class Fight:
    """一隻怪物目前的狀態。"""

    monster: Monster
    hp: int
    until: int
    damage: dict[int, int] = field(default_factory=dict)
    ready: dict[int, float] = field(default_factory=dict)
    log: list[str] = field(default_factory=list)
    elite: bool = False
    credit: dict[int, int] = field(default_factory=dict)  # 貢獻，獎金依此分配
    fighters: dict[int, Fighter] = field(default_factory=dict)
    effects: dict[str, Effect] = field(default_factory=dict)  # break、boost、shield、taunt 各只有一個
    poisons: dict[int, Effect] = field(default_factory=dict)
    next_attack: float = float("inf")  # 有人加入後才開始反擊
    strikes: int = 0
    charging: bool = False
    stun_ready: float = 0
    raised: dict[int, int] = field(default_factory=dict)  # 結束後升級的人

    @property
    def over(self) -> bool:
        return self.hp <= 0

    @property
    def max_hp(self) -> int:
        return self.monster.hp * (ELITE_HP if self.elite else 100) // 100

    @property
    def reward(self) -> int:
        return self.monster.reward * (ELITE_REWARD if self.elite else 100) // 100

    @property
    def exp(self) -> int:
        return max(10, self.max_hp // 10)

    @property
    def name(self) -> str:
        return ("精英" if self.elite else "") + self.monster.name

    def say(self, text: str) -> None:
        self.log = [*self.log[1 - LOG_LINES:], text]

    def effect(self, kind: str, now: float) -> Effect | None:
        found = self.effects.get(kind)
        return found if found and found.until > now else None

    def thank(self, user: int, amount: int) -> None:
        """增加貢獻。"""
        if amount > 0:
            self.credit[user] = self.credit.get(user, 0) + amount


def split_reward(reward: int, credit: dict[int, int]) -> dict[int, int]:
    """依貢獻比例分配，不足 1 元的部分捨去。"""
    total = sum(credit.values())
    return {user: reward * n // total for user, n in credit.items()} if total else {}


class Monsters:
    def __init__(self, wallet: Wallet, catalog: Catalog):
        self.wallet, self.catalog = wallet, catalog
        self.items, self.pets = Items(wallet, catalog), Pets(wallet, catalog)
        self.abilities, self.hunters = Abilities(wallet), Hunters(wallet, catalog)

    def pick(self) -> Monster:
        monsters = list(self.catalog.monsters.values())
        return rng.choices(monsters, [m.weight for m in monsters])[0]

    def start(self, now: int) -> Fight:
        monster, elite = self.pick(), rng.random() < ELITE_CHANCE
        fight = Fight(monster, 0, now + monster.minutes * 60 * (ELITE_MINUTES if elite else 100) // 100, elite=elite)
        fight.hp = fight.max_hp
        return fight

    # ---------- 玩家 ----------
    def enter(self, guild: int, user: int, fight: Fight, now: float) -> Fighter:
        """確認現在可以行動，第一次行動時加入戰鬥。"""
        self.tick(fight, now)
        if fight.over or now >= fight.until:
            raise BattleError("這隻怪物已經不在了。")
        fighter = fight.fighters.get(user)
        if fighter and not fighter.up:
            raise BattleError(f"你倒下了，還要 {int(fighter.down_until - now) + 1} 秒才能站起來，或等祭司救你。")
        if now < fight.ready.get(user, 0):
            raise BattleError(f"還要 {int(fight.ready[user] - now) + 1} 秒才能再行動。")
        if fighter is None:
            hunter = self.hunters.current(guild, user)
            hp = hunter.max_hp if hunter else PLAIN_HP
            fighter = fight.fighters[user] = Fighter(hunter, hp, hp)
            fight.next_attack = min(fight.next_attack, now + MONSTER_SECONDS)
        return fighter

    def act(self, user: int, fight: Fight, fighter: Fighter, now: float) -> None:
        fight.ready[user], fighter.acted, fighter.guard = now + COOLDOWN, now, False

    def strength(self, guild: int, user: int, fighter: Fighter, now: float) -> tuple[int, list[str]]:
        """這次行動的普通攻擊傷害，會消耗一次武器。"""
        hit, notes, hunter = rng.randint(*DAMAGE), [], fighter.hunter
        if hunter:
            hit = hit * hunter.job.attack // 100 + hunter.level // 2
        if weapon := self.items.spend_best(guild, user, "weapon"):
            hit += weapon.power
            notes.append(weapon.emoji)
        fit = [p for p in self.pets.of(guild, user, int(now)) if p.healthy]
        if fit:
            pet = max(fit, key=lambda p: p.level)
            hit += min(MAX_PET_BONUS, pet.level)
            notes.append(pet.stage.emoji)
        return hit * (100 + (hunter.passive("damage") if hunter else 0)) // 100, notes

    def deal(self, fight: Fight, user: int, amount: int, element: str, now: float) -> int:
        """套用弱點與隊友的效果後扣血，回傳實際傷害。"""
        if element and element == fight.monster.weak:
            amount = amount * (100 + WEAK_BONUS) // 100
        helpers = [e for kind in ("break", "boost") if (e := fight.effect(kind, now))]
        total = max(1, amount * (100 + sum(e.power for e in helpers)) // 100)
        hit = min(total, fight.hp)
        fight.hp -= hit
        fight.damage[user] = fight.damage.get(user, 0) + hit
        fight.thank(user, hit)
        for e in helpers:
            if e.user != user:
                fight.thank(e.user, amount * e.power // 100 * hit // total)  # 強化隊友也有貢獻
        return hit

    def strike(self, guild: int, user: int, fight: Fight, fighter: Fighter, now: float, percent: int = 100, hits: int = 1, element: str | None = None) -> tuple[int, str]:
        """攻擊，回傳 (總傷害, 說明)。"""
        base, notes = self.strength(guild, user, fighter, now)
        hunter, total = fighter.hunter, 0
        element = element or (hunter.job.element if hunter else "")  # 沒有職業就沒有屬性
        critical = CRITICAL + (hunter.passive("crit") / 100 if hunter else 0)
        crits = 0
        for _ in range(hits):
            if fight.over:
                break
            lucky = rng.random() < critical
            crits += lucky
            total += self.deal(fight, user, base * percent // 100 * (2 if lucky else 1), element, now)
        if element and element == fight.monster.weak:
            notes.append("🎯 弱點")
        if crits:
            notes.append("💥 爆擊" + (f" ×{crits}" if crits > 1 else ""))
        return total, f"造成 **{total}** 傷害 {' '.join(notes)}".strip()

    def attack(self, guild: int, user: int, fight: Fight, now: float) -> int:
        fighter = self.enter(guild, user, fight, now)
        self.act(user, fight, fighter, now)
        hit, text = self.strike(guild, user, fight, fighter, now)
        fight.say(f"<@{user}> {text}")
        return hit

    def guard(self, guild: int, user: int, fight: Fight, now: float) -> None:
        fighter = self.enter(guild, user, fight, now)
        self.act(user, fight, fighter, now)
        fighter.guard = True
        fight.say(f"🛡️ <@{user}> 正在防禦")

    def use_skill(self, guild: int, user: int, fight: Fight, index: int, now: float) -> Skill:
        if user not in fight.fighters:
            self.hunters.need(guild, user)
        fighter = self.enter(guild, user, fight, now)
        hunter = fighter.hunter
        if hunter is None:
            raise BattleError("你加入這場戰鬥時還沒有職業，下一隻怪物再用技能吧。")
        skill, level = hunter.job.skills[index], hunter.skills[index]
        if not level:
            raise BattleError(f"加入這場戰鬥時你還沒學會{skill.name}，可以用 `/怪物 職業` 學習。")
        if now < fighter.ready.get(index, 0):
            raise BattleError(f"{skill.name}還要 {int(fighter.ready[index] - now) + 1} 秒冷卻。")
        power = skill.at(level)
        head = f"{skill.emoji} <@{user}> **{skill.name}**"
        if skill.type == "heal":
            friend = min(fight.fighters.values(), key=lambda f: f.hp / f.max_hp)
            if friend.hp >= friend.max_hp:
                raise BattleError("大家都沒有受傷，先留著吧。")
            self.act(user, fight, fighter, now)
            amount = min(friend.max_hp - friend.hp, (power + hunter.level) * (100 + hunter.passive("healing")) // 100)
            fallen, friend.hp = not friend.up, friend.hp + amount
            target = next(u for u, f in fight.fighters.items() if f is friend)
            if fallen:
                friend.acted = now
            fight.thank(user, amount)
            fight.say(f"{head}：<@{target}> 恢復 {amount} 點血" + ("，重新站了起來！" if fallen else ""))
        else:
            self.act(user, fight, fighter, now)
            text = self.cast(guild, user, fight, fighter, skill, power, now)
            fight.say(f"{head}：{text}")
        fighter.ready[index] = now + skill.cooldown
        return skill

    def cast(self, guild: int, user: int, fight: Fight, fighter: Fighter, skill: Skill, power: int, now: float) -> str:
        effect = Effect(user, power, now + skill.seconds)
        if skill.type in ("shield", "boost"):
            self.apply(fight, skill.type, effect, now)
            return f"{skill.seconds} 秒內全隊" + (f"受到的傷害 -{power}%" if skill.type == "shield" else f"傷害 +{power}%")
        percent = power if skill.type in ("hit", "stun") else 100
        _, text = self.strike(guild, user, fight, fighter, now, percent, skill.hits, skill.element)
        if fight.over:
            return text
        if skill.type == "poison":
            base = sum(DAMAGE) // 2 * fighter.hunter.job.attack // 100 + fighter.hunter.level // 2
            fight.poisons[user] = Effect(user, max(1, base * power // 100), now + skill.seconds, now + POISON_SECONDS)
            text += f"，中毒 {skill.seconds} 秒"
        elif skill.type == "break":
            self.apply(fight, "break", effect, now)
            text += f"，{skill.seconds} 秒內怪物受到的傷害 +{power}%"
        elif skill.type == "taunt":
            fight.effects["taunt"] = effect
            text += f"，{skill.seconds} 秒內怪物只會攻擊自己"
        elif skill.type == "stun":
            text += "，" + self.stun(fight, user, now)
        return text

    def apply(self, fight: Fight, kind: str, effect: Effect, now: float) -> None:
        """同樣的效果不會疊加，只保留比較強的。"""
        old = fight.effect(kind, now)
        if old is None or effect.power >= old.power:
            fight.effects[kind] = effect

    def stun(self, fight: Fight, user: int, now: float) -> str:
        if now < fight.stun_ready:
            return "但怪物暫時不會再被暈眩"
        interrupted = fight.charging
        if interrupted:
            fight.thank(user, fight.monster.attack * 2)
            fight.strikes = 0
        fight.charging, fight.next_attack, fight.stun_ready = False, now + MONSTER_SECONDS, now + STUN_GAP
        return f"**打斷了{fight.monster.skill}！**" if interrupted else "怪物暈眩了"

    # ---------- 怪物 ----------
    def next_event(self, fight: Fight) -> float:
        """下一次需要 tick() 的時間。"""
        times = [fight.next_attack] + [p.next for p in fight.poisons.values()] + [f.down_until for f in fight.fighters.values() if not f.up]
        return min(times)

    def tick(self, fight: Fight, now: float) -> bool:
        """處理中毒、站起來與怪物攻擊，回傳畫面有沒有改變。"""
        changed = False
        while not fight.over and (when := self.next_event(fight)) <= min(now, fight.until):
            changed = True
            for user, poison in list(fight.poisons.items()):
                if poison.next <= when and not fight.over:
                    self.deal(fight, user, poison.power, "劇毒", when)
                    poison.next += POISON_SECONDS
                    if poison.next > poison.until:
                        del fight.poisons[user]
            for user, f in fight.fighters.items():
                if not f.up and f.down_until <= when:
                    f.hp, f.acted = f.max_hp // 2, when
                    fight.say(f"💫 <@{user}> 重新站了起來")
            if not fight.over and fight.next_attack <= when:
                self.monster_turn(fight, when)
        return changed

    def monster_turn(self, fight: Fight, now: float) -> None:
        fight.next_attack = now + MONSTER_SECONDS
        m = fight.monster
        active = [u for u, f in fight.fighters.items() if f.up and now - f.acted <= ACTIVE_SECONDS]
        if not active or not m.attack:
            fight.charging = False
            return
        fight.strikes += 1
        if fight.charging:
            fight.charging = False
            hurt = [f"<@{u}> {n}" for u in active if (n := self.hurt(fight, u, SKILL_PERCENT[m.skill_type], now))]
            text = f"☄️ {m.emoji} **{m.skill}**！" + ("、".join(hurt) or "沒有人受傷")
            if m.skill_type == "stun":
                for u in active:
                    fight.ready[u] = max(now, fight.ready.get(u, 0)) + 5
                text += "，行動延後 5 秒"
            elif m.skill_type == "heal":
                amount = min(fight.max_hp - fight.hp, fight.max_hp * SKILL_HEAL // 100)
                fight.hp += amount
                text += f"，怪物恢復 {amount} 點血"
            fight.say(text)
            return
        taunt = fight.effect("taunt", now)
        user = taunt.user if taunt and taunt.user in active else rng.choice(active)
        amount = self.hurt(fight, user, 100, now)
        fight.say(f"{m.emoji} 攻擊 <@{user}>，" + (f"**{amount}** 傷害" if amount else "被閃開了") + ("" if fight.fighters[user].up else "，倒下了！"))
        if m.skill and fight.strikes % SKILL_EVERY == SKILL_EVERY - 1:
            fight.charging = True

    def hurt(self, fight: Fight, user: int, percent: int, now: float) -> int:
        """攻擊一個人，回傳傷害，閃開時為 0。"""
        f = fight.fighters[user]
        if f.hunter and rng.random() * 100 < f.hunter.passive("dodge"):
            return 0
        full = amount = max(1, fight.monster.attack * rng.randint(80, 120) * percent * (ELITE_ATTACK if fight.elite else 100) // 1_000_000)
        taunt, shield = fight.effect("taunt", now), fight.effect("shield", now)
        if f.guard:
            amount = amount * (100 - GUARD_PERCENT) // 100
            f.guard = False
        if taunt and taunt.user == user:
            amount = amount * (100 - taunt.power) // 100
        if shield:
            before, amount = amount, amount * (100 - shield.power) // 100
            fight.thank(shield.user, before - amount)
        amount = max(1, min(f.hp, amount))
        if taunt and taunt.user == user:
            fight.thank(user, full)  # 替隊友擋下的攻擊
        f.hp -= amount
        if not f.up:
            f.down_until, f.guard = now + DOWN_SECONDS, False
        return amount

    # ---------- 獎勵 ----------
    def reward(self, guild: int, fight: Fight) -> dict[int, int]:
        """發獎金與職業經驗。每個有貢獻的人經驗都相同。"""
        shares = split_reward(fight.reward, fight.credit)
        with self.wallet.db:
            for user, money in shares.items():
                if money:
                    self.wallet._change(guild, user, money, f"擊倒{fight.name}")
                self.abilities._train(guild, user, "力量", 5)
                fighter = fight.fighters.get(user)
                if fighter and fighter.hunter and (level := self.hunters._gain(guild, user, fighter.hunter.job, fight.exp)):
                    fight.raised[user] = level
        return shares
