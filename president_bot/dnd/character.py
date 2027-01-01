"""DND 角色的建立、成長與裝備。"""

import json
from dataclasses import dataclass

from ..wallet import UserError, Wallet
from .content import ABILITIES, Job, Race, World
from .dice import d

SCHEMA = """
CREATE TABLE IF NOT EXISTS dnd_characters (
    guild_id INTEGER NOT NULL, user_id INTEGER NOT NULL, race TEXT NOT NULL, job TEXT NOT NULL, scores TEXT NOT NULL,
    exp INTEGER NOT NULL DEFAULT 0, weapon INTEGER NOT NULL DEFAULT 0, armor INTEGER NOT NULL DEFAULT 0, potions INTEGER NOT NULL DEFAULT 0,
    wins INTEGER NOT NULL DEFAULT 0, PRIMARY KEY (guild_id, user_id)
);
CREATE TABLE IF NOT EXISTS dnd_drafts (
    guild_id INTEGER NOT NULL, user_id INTEGER NOT NULL, rolled INTEGER NOT NULL, dice TEXT NOT NULL, PRIMARY KEY (guild_id, user_id)
);
"""
MAX_LEVEL = 12
MAX_ROLLS = 3
GEAR_PRICES = (2_000, 10_000, 40_000)  # 武器與護甲強化到 +1、+2、+3 的價格
POTION_PRICE, MAX_POTIONS = 100, 5


class CharacterError(UserError):
    pass


def level_exp(level: int) -> int:
    """升到 level 級所需的累計經驗。"""
    return 50 * level * (level - 1)


@dataclass(frozen=True)
class Character:
    race: Race
    job: Job
    scores: dict[str, int]  # 已經包含種族加成
    exp: int = 0
    weapon: int = 0
    armor: int = 0
    potions: int = 0
    wins: int = 0

    @property
    def level(self) -> int:
        return max(n for n in range(1, MAX_LEVEL + 1) if self.exp >= level_exp(n))

    def mod(self, ability: str) -> int:
        """屬性調整值。主要屬性在 4 級與 8 級各提升 2 點。"""
        raised = 2 * (self.level // 4 if self.level < 12 else 2) if ability == self.job.main else 0
        return (min(20, self.scores[ability] + raised) - 10) // 2

    @property
    def proficiency(self) -> int:
        return 2 + (self.level - 1) // 4

    def check(self, ability: str) -> int:
        """屬性檢定的加值。"""
        return self.mod(ability) + (self.proficiency if ability in self.job.trained else 0)

    @property
    def max_hp(self) -> int:
        die, con = self.job.hit_die, self.mod("體質")
        return max(self.level, die + con + (self.level - 1) * (die // 2 + 1 + con))

    @property
    def ac(self) -> int:
        return self.job.armor + max(0, min(self.job.dex_cap, self.mod("敏捷"))) + self.armor

    @property
    def attack(self) -> int:
        return self.mod(self.job.main) + self.proficiency + self.weapon

    @property
    def tier(self) -> int:
        """普通攻擊的骰子倍數。"""
        return 1 + (self.level >= 5) + (self.level >= 11)

    @property
    def skill_uses(self) -> int:
        return 2 + self.level // 4


class Characters:
    def __init__(self, wallet: Wallet, world: World):
        self.wallet, self.db, self.world = wallet, wallet.db, world
        self.db.executescript(SCHEMA)

    def get(self, guild: int, user: int) -> Character | None:
        row = self.db.execute(
            "SELECT race, job, scores, exp, weapon, armor, potions, wins FROM dnd_characters WHERE guild_id = ? AND user_id = ?", (guild, user)
        ).fetchone()
        if row is None:
            return None
        race, job, scores, *rest = row
        if race not in self.world.races or job not in self.world.jobs:
            raise CharacterError(f"清單裡找不到你的種族或職業（{race}、{job}），請管理員把它加回 dnd_classes.toml。")
        return Character(self.world.races[race], self.world.jobs[job], json.loads(scores), *rest)

    def need(self, guild: int, user: int) -> Character:
        if (found := self.get(guild, user)) is None:
            raise CharacterError("你還沒有角色，先用 `/地下城 角色` 建立一個。")
        return found

    # ---------- 建立 ----------
    def draft(self, guild: int, user: int) -> tuple[int, list[int]]:
        """(擲過幾次, 目前的六個數字)。還沒擲過時為 (0, [])。"""
        row = self.db.execute("SELECT rolled, dice FROM dnd_drafts WHERE guild_id = ? AND user_id = ?", (guild, user)).fetchone()
        return (row[0], json.loads(row[1])) if row else (0, [])

    def roll(self, guild: int, user: int) -> list[int]:
        """擲六次 4d6，各取最高三顆。次數會存檔，重開面板也不能多擲。"""
        rolled, _ = self.draft(guild, user)
        if rolled >= MAX_ROLLS:
            raise CharacterError(f"最多擲 {MAX_ROLLS} 次，就用這組吧。")
        dice = sorted((sum(sorted(d(6) for _ in range(4))[1:]) for _ in ABILITIES), reverse=True)
        with self.db:
            self.db.execute("INSERT OR REPLACE INTO dnd_drafts VALUES (?, ?, ?, ?)", (guild, user, rolled + 1, json.dumps(dice)))
        return dice

    @staticmethod
    def assign(dice: list[int], race: Race, job: Job) -> dict[str, int]:
        """依職業的重要順序分配，再加上種族加成。"""
        scores = dict(zip(job.order, dice))
        for ability, n in race.bonus:
            scores[ability] += n
        return scores

    def create(self, guild: int, user: int, race: Race, job: Job) -> Character:
        _, dice = self.draft(guild, user)
        if not dice:
            raise CharacterError("先擲屬性吧。")
        if self.get(guild, user):
            raise CharacterError("你已經有角色了。")
        scores = self.assign(dice, race, job)
        with self.db:
            self.db.execute(
                "INSERT INTO dnd_characters (guild_id, user_id, race, job, scores) VALUES (?, ?, ?, ?, ?)",
                (guild, user, race.id, job.id, json.dumps(scores, ensure_ascii=False)),
            )
            self.db.execute("DELETE FROM dnd_drafts WHERE guild_id = ? AND user_id = ?", (guild, user))
        return Character(race, job, scores)

    def retire(self, guild: int, user: int) -> None:
        with self.db:
            self.db.execute("DELETE FROM dnd_characters WHERE guild_id = ? AND user_id = ?", (guild, user))

    # ---------- 裝備 ----------
    def upgrade(self, guild: int, user: int, slot: str) -> int:
        """強化 weapon 或 armor，回傳強化後的數字。"""
        if slot not in ("weapon", "armor"):
            raise ValueError(slot)
        now = getattr(self.need(guild, user), slot)
        if now >= len(GEAR_PRICES):
            raise CharacterError("已經強化到最高了。")
        with self.db:
            self.wallet._change(guild, user, -GEAR_PRICES[now], "地下城：強化裝備")
            self.db.execute(f"UPDATE dnd_characters SET {slot} = {slot} + 1 WHERE guild_id = ? AND user_id = ?", (guild, user))
        return now + 1

    def buy_potion(self, guild: int, user: int) -> int:
        n = self.need(guild, user).potions
        if n >= MAX_POTIONS:
            raise CharacterError(f"最多帶 {MAX_POTIONS} 瓶藥水。")
        with self.db:
            self.wallet._change(guild, user, -POTION_PRICE, "地下城：治療藥水")
            self.db.execute("UPDATE dnd_characters SET potions = potions + 1 WHERE guild_id = ? AND user_id = ?", (guild, user))
        return n + 1

    def drink(self, guild: int, user: int) -> bool:
        """喝掉一瓶，沒有藥水時回傳 False。"""
        with self.db:
            return bool(self.db.execute(
                "UPDATE dnd_characters SET potions = potions - 1 WHERE guild_id = ? AND user_id = ? AND potions > 0", (guild, user)
            ).rowcount)

    def reward(self, guild: int, prizes: dict[int, tuple[int, int]], won: bool) -> dict[int, int]:
        """發給每個人 (錢, 經驗)，回傳升級的人與新等級。冒險途中退休的角色只拿到錢。"""
        raised = {}
        with self.db:
            for user, (gold, exp) in prizes.items():
                before = self.get(guild, user)
                if gold:
                    self.wallet._change(guild, user, gold, "地下城：寶藏")
                if before is None:
                    continue
                self.db.execute(
                    "UPDATE dnd_characters SET exp = MIN(?, exp + ?), wins = wins + ? WHERE guild_id = ? AND user_id = ?",
                    (level_exp(MAX_LEVEL), exp, won, guild, user),
                )
                if (level := self.get(guild, user).level) > before.level:
                    raised[user] = level
        return raised
