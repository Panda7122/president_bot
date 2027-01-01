"""成員的能力值與駕照。做事情會增加對應能力的經驗，等級影響釣魚、打獵與搶劫。"""

from datetime import datetime

from .games.casino import rng
from .wallet import TAIPEI, UserError, Wallet

SCHEMA = """
CREATE TABLE IF NOT EXISTS abilities (
    guild_id INTEGER NOT NULL, user_id INTEGER NOT NULL, name TEXT NOT NULL,
    exp INTEGER NOT NULL, day TEXT NOT NULL, today INTEGER NOT NULL,
    PRIMARY KEY (guild_id, user_id, name)
);
CREATE TABLE IF NOT EXISTS licenses (guild_id INTEGER NOT NULL, user_id INTEGER NOT NULL, PRIMARY KEY (guild_id, user_id));
"""
# 名稱: (圖示, 效果, 訓練方式)，工作能訓練的能力另外寫在 jobs.toml
ABILITIES = {
    "力量": ("💪", "打獵成功率、搶劫的強攻手", "打獵、擊倒怪物、搶劫當強攻手"),
    "潛行": ("🥷", "打獵成功率、搶劫的潛行者", "打獵、搶劫當潛行者"),
    "技術": ("💻", "搶劫的駭客", "下完棋或打完牌、搶劫當駭客"),
    "駕駛": ("🚗", "搶劫的車手、考駕照的通過率", "搶劫當車手"),
    "耐心": ("🧘", "釣魚釣到好魚的機率與收竿時間", "釣魚"),
}
MAX_LEVEL = 20
DAILY_EXP = 60  # 每項能力每天最多獲得的經驗，避免一直洗
LICENSE_PER_LEVEL, MAX_PASS = 2, 95


class AbilityError(UserError):
    pass


def level_exp(level: int) -> int:
    """升到 level 級所需的累計經驗。"""
    return 5 * level * (level + 1)


def level_of(exp: int) -> int:
    return max(n for n in range(MAX_LEVEL + 1) if exp >= level_exp(n))


class Abilities:
    def __init__(self, wallet: Wallet):
        self.wallet, self.db = wallet, wallet.db
        self.db.executescript(SCHEMA)

    def exp(self, guild: int, user: int) -> dict[str, int]:
        rows = dict(self.db.execute("SELECT name, exp FROM abilities WHERE guild_id = ? AND user_id = ?", (guild, user)))
        return {name: rows.get(name, 0) for name in ABILITIES}

    def level(self, guild: int, user: int, name: str) -> int:
        return level_of(self.exp(guild, user)[name])

    def _train(self, guild: int, user: int, name: str, amount: int, now: datetime | None = None) -> str:
        """增加經驗，必須在交易中呼叫。回傳給玩家看的文字，今天已達上限時為空字串。"""
        day = (now or datetime.now(TAIPEI)).astimezone(TAIPEI).date().isoformat()
        exp, last, today = self.db.execute(
            "SELECT exp, day, today FROM abilities WHERE guild_id = ? AND user_id = ? AND name = ?", (guild, user, name)
        ).fetchone() or (0, day, 0)
        today = today if last == day else 0
        gain = min(amount, DAILY_EXP - today, level_exp(MAX_LEVEL) - exp)
        if gain <= 0:
            return ""
        self.db.execute("INSERT OR REPLACE INTO abilities VALUES (?, ?, ?, ?, ?, ?)", (guild, user, name, exp + gain, day, today + gain))
        level = level_of(exp + gain)
        return f"{ABILITIES[name][0]} {name}經驗 +{gain}" + (f"，升到 **{level}** 級！" if level > level_of(exp) else "")

    def train(self, guild: int, user: int, name: str, amount: int) -> str:
        with self.db:
            return self._train(guild, user, name, amount)

    # ---------- 駕照 ----------
    def licensed(self, guild: int, user: int) -> bool:
        return bool(self.db.execute("SELECT 1 FROM licenses WHERE guild_id = ? AND user_id = ?", (guild, user)).fetchone())

    def pass_rate(self, guild: int, user: int, base: int) -> int:
        return min(MAX_PASS, base + LICENSE_PER_LEVEL * self.level(guild, user, "駕駛"))

    def exam(self, guild: int, user: int, price: int, base: int) -> bool:
        """繳費考一次駕照，回傳有沒有通過。沒通過不退費。"""
        if self.licensed(guild, user):
            raise AbilityError("你已經有駕照了。")
        passed = rng.randrange(100) < self.pass_rate(guild, user, base)
        with self.db:
            if price:
                self.wallet._change(guild, user, -price, "考駕照")
            if passed:
                self.db.execute("INSERT INTO licenses VALUES (?, ?)", (guild, user))
        return passed
