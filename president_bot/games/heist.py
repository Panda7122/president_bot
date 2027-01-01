"""搶劫行動規則，不依賴 Discord。目標都是 NPC，不會影響其他成員的錢。"""

from dataclasses import dataclass

from .casino import rng

ROLES = {"駭客": "💻", "打手": "💪", "偵察": "🔭", "司機": "🚗"}
ROLE_BONUS = 20
STAGES = 3
MAX_ALARMS = 2  # 失敗幾次就被捕
MIN_CHANCE, MAX_CHANCE = 20, 95


@dataclass(frozen=True)
class Target:
    name: str
    emoji: str
    crew: int  # 最少人數
    gear: int  # 每人的裝備費
    loot: int  # 每人的基本收穫
    difficulty: int  # 每關降低的成功率（%）


TARGETS = {
    t.name: t
    for t in (
        Target("便利商店", "🏪", 1, 100, 250, 0),
        Target("珠寶店", "💎", 2, 150, 450, 10),
        Target("中央銀行", "🏦", 3, 250, 850, 20),
    )
}


@dataclass(frozen=True)
class Option:
    text: str
    role: str  # 隊伍中有這個角色時提高成功率
    chance: int
    bonus: int  # 成功時的收穫倍率（%）


@dataclass(frozen=True)
class Event:
    text: str
    options: tuple[Option, Option, Option]  # 由穩健到冒險


EVENTS = (
    Event("門口有監視器", (Option("找出死角繞過去", "偵察", 75, 100), Option("駭入監視系統", "駭客", 60, 130), Option("直接砸掉", "打手", 45, 170))),
    Event("一名警衛走了過來", (Option("躲到他離開", "偵察", 75, 100), Option("假裝是送貨的", "司機", 60, 130), Option("把他打暈", "打手", 45, 170))),
    Event("金庫上了電子鎖", (Option("慢慢解密碼", "駭客", 75, 100), Option("找備用鑰匙", "偵察", 60, 130), Option("用車子撞開", "司機", 45, 170))),
    Event("警報器突然閃爍", (Option("切斷電源", "駭客", 75, 100), Option("加快動作裝袋", "打手", 60, 130), Option("無視它，多拿一點", "司機", 45, 170))),
    Event("外面傳來警笛聲", (Option("從後巷開車離開", "司機", 75, 100), Option("發出假消息引開警察", "駭客", 60, 130), Option("正面衝出去", "打手", 45, 170))),
    Event("發現一間上鎖的密室", (Option("從通風管觀察", "偵察", 75, 100), Option("把門撞開", "打手", 60, 130), Option("破解生物辨識鎖", "駭客", 45, 170))),
)


def chance(option: Option, roles: set[str], target: Target, police: int) -> int:
    value = option.chance + (ROLE_BONUS if option.role in roles else 0) - target.difficulty - police
    return max(MIN_CHANCE, min(MAX_CHANCE, value))


class Heist:
    def __init__(self, target: Target, roles: dict[int, str], police: int = 0):
        """roles 為每位隊員的角色，police 為警察局的加成。"""
        self.target, self.roles, self.police = target, roles, police
        self.events = rng.sample(EVENTS, STAGES)
        self.stage = self.alarms = 0
        self.multiplier = 100

    @property
    def event(self) -> Event:
        return self.events[self.stage]

    @property
    def caught(self) -> bool:
        return self.alarms >= MAX_ALARMS

    @property
    def done(self) -> bool:
        return self.caught or self.stage >= STAGES

    def chance(self, choice: int) -> int:
        return chance(self.event.options[choice], set(self.roles.values()), self.target, self.police)

    def decide(self, votes: dict[int, int]) -> int:
        """多數決，平手時從最高票中隨機；沒有人投票則走最穩健的。"""
        if not votes:
            return 0
        counts = [list(votes.values()).count(i) for i in range(3)]
        return rng.choice([i for i, n in enumerate(counts) if n == max(counts)])

    def attempt(self, choice: int) -> bool:
        success = rng.randrange(100) < self.chance(choice)
        if success:
            self.multiplier = self.multiplier * self.event.options[choice].bonus // 100
        else:
            self.alarms += 1
        self.stage += 1
        return success

    @property
    def payout(self) -> int:
        """每人最後拿回的金額；成功時退還裝備費。"""
        return 0 if self.caught else self.target.gear + self.target.loot * self.multiplier // 100
