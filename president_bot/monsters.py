"""打怪的傷害與獎金。"""

from dataclasses import dataclass, field

from .abilities import Abilities
from .catalog import Catalog, Monster
from .games.casino import rng
from .pets import Pets
from .shop import Items
from .wallet import UserError, Wallet

COOLDOWN = 10
DAMAGE = (8, 12)
CRITICAL = 0.1
MAX_PET_BONUS = 10


class BattleError(UserError):
    pass


@dataclass
class Fight:
    """一隻怪物目前的狀態。"""

    monster: Monster
    hp: int
    until: int
    damage: dict[int, int] = field(default_factory=dict)
    ready: dict[int, float] = field(default_factory=dict)
    log: list[str] = field(default_factory=list)

    @property
    def over(self) -> bool:
        return self.hp <= 0


def split_reward(reward: int, damage: dict[int, int]) -> dict[int, int]:
    """依傷害比例分配，不足 1 元的部分捨去。"""
    total = sum(damage.values())
    return {user: reward * n // total for user, n in damage.items()} if total else {}


class Monsters:
    def __init__(self, wallet: Wallet, catalog: Catalog):
        self.wallet, self.catalog = wallet, catalog
        self.items, self.pets = Items(wallet, catalog), Pets(wallet, catalog)
        self.abilities = Abilities(wallet)

    def pick(self) -> Monster:
        monsters = list(self.catalog.monsters.values())
        return rng.choices(monsters, [m.weight for m in monsters])[0]

    def start(self, now: int) -> Fight:
        monster = self.pick()
        return Fight(monster, monster.hp, now + monster.minutes * 60)

    def attack(self, guild: int, user: int, fight: Fight, now: float) -> int:
        if fight.over or now >= fight.until:
            raise BattleError("這隻怪物已經不在了。")
        if now < fight.ready.get(user, 0):
            raise BattleError(f"還要 {int(fight.ready[user] - now) + 1} 秒才能再攻擊。")
        fight.ready[user] = now + COOLDOWN
        hit, notes = rng.randint(*DAMAGE), []
        if weapon := self.items.spend_best(guild, user, "weapon"):
            hit += weapon.power
            notes.append(weapon.emoji)
        fit = [p for p in self.pets.of(guild, user, int(now)) if p.healthy]
        if fit:
            pet = max(fit, key=lambda p: p.level)
            hit += min(MAX_PET_BONUS, pet.level)
            notes.append(pet.stage.emoji)
        if rng.random() < CRITICAL:
            hit *= 2
            notes.append("💥 爆擊")
        hit = min(hit, fight.hp)
        fight.hp -= hit
        fight.damage[user] = fight.damage.get(user, 0) + hit
        fight.log = [*fight.log[-4:], f"<@{user}> 造成 **{hit}** 傷害 {' '.join(notes)}".strip()]
        return hit

    def reward(self, guild: int, fight: Fight) -> dict[int, int]:
        shares = split_reward(fight.monster.reward, fight.damage)
        with self.wallet.db:
            for user, money in shares.items():
                if money:
                    self.wallet._change(guild, user, money, f"擊倒{fight.monster.name}")
                self.abilities._train(guild, user, "力量", 5)
        return shares
