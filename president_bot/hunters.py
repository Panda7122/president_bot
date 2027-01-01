"""打怪職業的等級與技能點。"""

import json
from dataclasses import dataclass

from .catalog import MAX_SKILL_LEVEL, Catalog, HunterJob, Skill
from .wallet import UserError, Wallet

SCHEMA = """
CREATE TABLE IF NOT EXISTS hunters (guild_id INTEGER NOT NULL, user_id INTEGER NOT NULL, job TEXT NOT NULL, PRIMARY KEY (guild_id, user_id));
CREATE TABLE IF NOT EXISTS hunter_jobs (
    guild_id INTEGER NOT NULL, user_id INTEGER NOT NULL, job TEXT NOT NULL, exp INTEGER NOT NULL DEFAULT 0, skills TEXT NOT NULL DEFAULT '[0, 0, 0, 0]',
    PRIMARY KEY (guild_id, user_id, job)
);
"""
MAX_LEVEL = 15
HP_PER_LEVEL = 5
RESET_PRICE = 500


class HunterError(UserError):
    pass


def level_exp(level: int) -> int:
    """升到 level 級所需的累計經驗。"""
    return 20 * level * (level - 1)


@dataclass(frozen=True)
class Hunter:
    job: HunterJob
    exp: int
    skills: tuple[int, ...]  # 各技能的等級，0 代表還沒學

    @property
    def level(self) -> int:
        return max(n for n in range(1, MAX_LEVEL + 1) if self.exp >= level_exp(n))

    @property
    def points(self) -> int:
        """還沒用的技能點，每級一點。"""
        return self.level - sum(self.skills)

    def passive(self, kind: str) -> int:
        skill, level = self.job.skills[-1], self.skills[-1]
        return skill.at(level) if level and skill.type == kind else 0

    @property
    def max_hp(self) -> int:
        return (self.job.hp + HP_PER_LEVEL * (self.level - 1)) * (100 + self.passive("tough")) // 100


class Hunters:
    def __init__(self, wallet: Wallet, catalog: Catalog):
        self.wallet, self.db, self.catalog = wallet, wallet.db, catalog
        self.db.executescript(SCHEMA)

    def of(self, guild: int, user: int, job: HunterJob) -> Hunter:
        """這個職業的進度，沒有練過時是 1 級。"""
        row = self.db.execute("SELECT exp, skills FROM hunter_jobs WHERE guild_id = ? AND user_id = ? AND job = ?", (guild, user, job.id)).fetchone()
        return Hunter(job, row[0], tuple(json.loads(row[1]))) if row else Hunter(job, 0, (0,) * len(job.skills))

    def current(self, guild: int, user: int) -> Hunter | None:
        row = self.db.execute("SELECT job FROM hunters WHERE guild_id = ? AND user_id = ?", (guild, user)).fetchone()
        job = self.catalog.hunters.get(row[0]) if row else None
        return self.of(guild, user, job) if job else None

    def need(self, guild: int, user: int) -> Hunter:
        if (found := self.current(guild, user)) is None:
            raise HunterError("你還沒有職業，先用 `/怪物 職業` 選一個。")
        return found

    def choose(self, guild: int, user: int, job: HunterJob) -> None:
        with self.db:
            self.db.execute("INSERT OR REPLACE INTO hunters VALUES (?, ?, ?)", (guild, user, job.id))
            self.db.execute("INSERT OR IGNORE INTO hunter_jobs (guild_id, user_id, job) VALUES (?, ?, ?)", (guild, user, job.id))

    def _save(self, guild: int, user: int, job: HunterJob, skills: list[int]) -> None:
        self.db.execute("UPDATE hunter_jobs SET skills = ? WHERE guild_id = ? AND user_id = ? AND job = ?", (json.dumps(skills), guild, user, job.id))

    def learn(self, guild: int, user: int, index: int) -> tuple[Skill, int]:
        """用一點技能點學習或升級，回傳技能與新等級。"""
        hunter = self.need(guild, user)
        skill, skills = hunter.job.skills[index], list(hunter.skills)
        if skills[index] >= MAX_SKILL_LEVEL:
            raise HunterError(f"{skill.name}已經滿級了。")
        if hunter.level < skill.level:
            raise HunterError(f"{skill.name}要 {skill.level} 級才能學。")
        if hunter.points <= 0:
            raise HunterError("沒有技能點了，打倒怪物升級就能獲得。")
        skills[index] += 1
        with self.db:
            self._save(guild, user, hunter.job, skills)
        return skill, skills[index]

    def reset(self, guild: int, user: int) -> int:
        """花錢重置目前職業的技能，回傳拿回的點數。"""
        hunter = self.need(guild, user)
        if not (spent := sum(hunter.skills)):
            raise HunterError("你還沒有學任何技能。")
        with self.db:
            self.wallet._change(guild, user, -RESET_PRICE, "打怪：重置技能")
            self._save(guild, user, hunter.job, [0] * len(hunter.skills))
        return spent

    def _gain(self, guild: int, user: int, job: HunterJob, exp: int) -> int:
        """增加經驗，必須在交易中呼叫。有升級時回傳新等級，否則為 0。"""
        before = self.of(guild, user, job).level
        self.db.execute(
            "UPDATE hunter_jobs SET exp = MIN(?, exp + ?) WHERE guild_id = ? AND user_id = ? AND job = ?", (level_exp(MAX_LEVEL), exp, guild, user, job.id)
        )
        after = self.of(guild, user, job).level
        return after if after > before else 0
