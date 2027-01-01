"""農場、城市建設與冷卻時間的規則和資料存取。與錢包共用資料庫，同一個動作在同一筆交易中完成。"""

from dataclasses import dataclass

from .wallet import Wallet

SCHEMA = """
CREATE TABLE IF NOT EXISTS farms (
    guild_id INTEGER NOT NULL, user_id INTEGER NOT NULL,
    exp INTEGER NOT NULL DEFAULT 0, plots INTEGER NOT NULL DEFAULT 4,
    PRIMARY KEY (guild_id, user_id)
);
CREATE TABLE IF NOT EXISTS farm_crops (
    guild_id INTEGER NOT NULL, user_id INTEGER NOT NULL, plot INTEGER NOT NULL,
    crop TEXT NOT NULL, ready_at INTEGER NOT NULL, watered INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (guild_id, user_id, plot)
);
CREATE TABLE IF NOT EXISTS city_buildings (
    guild_id INTEGER NOT NULL, building TEXT NOT NULL,
    level INTEGER NOT NULL DEFAULT 0, money INTEGER NOT NULL DEFAULT 0, materials INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (guild_id, building)
);
CREATE TABLE IF NOT EXISTS city_contributions (
    guild_id INTEGER NOT NULL, user_id INTEGER NOT NULL,
    money INTEGER NOT NULL DEFAULT 0, materials INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (guild_id, user_id)
);
CREATE TABLE IF NOT EXISTS cooldowns (
    guild_id INTEGER NOT NULL, user_id INTEGER NOT NULL, key TEXT NOT NULL, until INTEGER NOT NULL,
    PRIMARY KEY (guild_id, user_id, key)
);
"""


class TownError(Exception):
    """可以直接顯示給使用者的錯誤。"""


# ---------- 農場 ----------
@dataclass(frozen=True)
class Crop:
    name: str
    emoji: str
    level: int
    cost: int
    price: int
    minutes: int
    exp: int


CROPS = {
    c.name: c
    for c in (
        Crop("小白菜", "🥬", 1, 10, 16, 10, 2),
        Crop("紅蘿蔔", "🥕", 2, 30, 50, 60, 8),
        Crop("玉米", "🌽", 3, 80, 140, 240, 25),
        Crop("番茄", "🍅", 5, 150, 260, 480, 45),
        Crop("草莓", "🍓", 7, 300, 480, 720, 65),
        Crop("西瓜", "🍉", 10, 600, 950, 1_440, 120),
    )
}
START_PLOTS, MAX_PLOTS = 4, 12
WATER_SAVES = 0.2  # 澆水減少的成長時間比例


def farm_level(exp: int) -> int:
    level = 1
    while exp >= level_exp(level + 1):
        level += 1
    return level


def level_exp(level: int) -> int:
    """升到 level 級所需的累計經驗。"""
    return 15 * level * (level - 1)


def plot_price(plots: int) -> int:
    """從 plots 塊擴建到下一塊的價格。"""
    return 500 * (plots - START_PLOTS + 1)


@dataclass(frozen=True)
class Plot:
    index: int
    crop: Crop
    ready_at: int
    watered: bool


@dataclass(frozen=True)
class FarmState:
    exp: int
    plots: int
    planted: dict[int, Plot]

    @property
    def level(self) -> int:
        return farm_level(self.exp)


# ---------- 城市 ----------
@dataclass(frozen=True)
class Building:
    name: str
    emoji: str
    effect: str  # 以 {n} 代表目前等級的加成數字
    per_level: int


BUILDINGS = {
    b.name: b
    for b in (
        Building("市政廳", "🏛️", "其他建築最高可到 {n} 級", 1),
        Building("銀行", "🏦", "每日簽到多領 {n} 元", 50),
        Building("農會", "🌾", "作物售價 +{n}%", 2),
        Building("工廠", "🏭", "上工產出的建材 +{n}%", 10),
        Building("警察局", "🚓", "搶劫每關的成功率 -{n}%，但不會低於 20%", 2),
    )
}
HALL = "市政廳"
MAX_LEVEL = 10
WORK_MATERIALS, WORK_WAGE, WORK_COOLDOWN = 10, 50, 3_600


def building_cost(level: int) -> tuple[int, int]:
    """從 level 升到下一級所需的 (金錢, 建材)。"""
    return 2_000 * (level + 1) ** 2, 20 * (level + 1) ** 2


@dataclass(frozen=True)
class BuildingState:
    building: Building
    level: int
    money: int
    materials: int

    @property
    def bonus(self) -> int:
        return self.level * self.building.per_level


class Town:
    def __init__(self, wallet: Wallet):
        self.wallet, self.db = wallet, wallet.db
        self.db.executescript(SCHEMA)

    # ---------- 冷卻 ----------
    def ready_at(self, guild: int, user: int, key: str) -> int:
        row = self.db.execute(
            "SELECT until FROM cooldowns WHERE guild_id = ? AND user_id = ? AND key = ?", (guild, user, key)
        ).fetchone()
        return row[0] if row else 0

    def _cool(self, guild: int, user: int, key: str, until: int) -> None:
        self.db.execute("INSERT OR REPLACE INTO cooldowns VALUES (?, ?, ?, ?)", (guild, user, key, until))

    def set_cooldown(self, guild: int, user: int, key: str, until: int) -> None:
        with self.db:
            self._cool(guild, user, key, until)

    # ---------- 農場 ----------
    def farm(self, guild: int, user: int) -> FarmState:
        row = self.db.execute("SELECT exp, plots FROM farms WHERE guild_id = ? AND user_id = ?", (guild, user)).fetchone()
        planted = {
            i: Plot(i, CROPS[crop], ready, bool(watered))
            for i, crop, ready, watered in self.db.execute(
                "SELECT plot, crop, ready_at, watered FROM farm_crops WHERE guild_id = ? AND user_id = ?", (guild, user)
            )
        }
        return FarmState(*(row or (0, START_PLOTS)), planted)

    def plant(self, guild: int, user: int, name: str, count: int, now: int) -> int:
        """在空地種下最多 count 格，買不起時盡量種，回傳實際種下的格數。"""
        crop, farm = CROPS[name], self.farm(guild, user)
        if farm.level < crop.level:
            raise TownError(f"{crop.name}需要農場 {crop.level} 級。")
        empty = [i for i in range(farm.plots) if i not in farm.planted]
        if not empty:
            raise TownError("沒有空地了，先收成或擴建吧。")
        balance = self.wallet.balance(guild, user)
        count = min(count, len(empty), balance // crop.cost)
        if count == 0:
            raise TownError(f"餘額不足，{crop.name}種子一份 {crop.cost:,} 元，目前只有 {balance:,} 元。")
        with self.db:
            self.wallet._change(guild, user, -crop.cost * count, f"農場：購買{crop.name}種子")
            self.db.executemany(
                "INSERT INTO farm_crops (guild_id, user_id, plot, crop, ready_at) VALUES (?, ?, ?, ?, ?)",
                [(guild, user, i, name, now + crop.minutes * 60) for i in empty[:count]],
            )
        return count

    def water(self, guild: int, user: int, now: int) -> int:
        """澆所有還沒澆過、尚未成熟的作物，回傳格數。每份作物只能澆一次。"""
        targets = [p for p in self.farm(guild, user).planted.values() if not p.watered and p.ready_at > now]
        if not targets:
            raise TownError("沒有需要澆水的作物，每份作物只能澆一次。")
        with self.db:
            self.db.executemany(
                "UPDATE farm_crops SET watered = 1, ready_at = ? WHERE guild_id = ? AND user_id = ? AND plot = ?",
                [(p.ready_at - int(p.crop.minutes * 60 * WATER_SAVES), guild, user, p.index) for p in targets],
            )
        return len(targets)

    def harvest(self, guild: int, user: int, now: int) -> tuple[int, int, int, bool]:
        """收成所有成熟的作物，回傳 (格數, 收入, 經驗, 是否升級)。"""
        farm = self.farm(guild, user)
        ripe = [p for p in farm.planted.values() if p.ready_at <= now]
        if not ripe:
            raise TownError("還沒有成熟的作物。")
        income = sum(p.crop.price for p in ripe) * (100 + self.bonus(guild, "農會")) // 100
        exp = sum(p.crop.exp for p in ripe)
        with self.db:
            self.db.executemany(
                "DELETE FROM farm_crops WHERE guild_id = ? AND user_id = ? AND plot = ?", [(guild, user, p.index) for p in ripe]
            )
            self.db.execute(
                "INSERT INTO farms (guild_id, user_id, exp) VALUES (?, ?, ?) ON CONFLICT DO UPDATE SET exp = exp + excluded.exp",
                (guild, user, exp),
            )
            self.wallet._change(guild, user, income, "農場：收成")
        return len(ripe), income, exp, farm_level(farm.exp + exp) > farm.level

    def expand(self, guild: int, user: int) -> int:
        """擴建一塊地，回傳花費。"""
        farm = self.farm(guild, user)
        if farm.plots >= MAX_PLOTS:
            raise TownError("農場已經擴建到最大了。")
        price = plot_price(farm.plots)
        with self.db:
            self.wallet._change(guild, user, -price, "農場：擴建")
            self.db.execute(
                "INSERT INTO farms (guild_id, user_id, plots) VALUES (?, ?, ?) ON CONFLICT DO UPDATE SET plots = excluded.plots",
                (guild, user, farm.plots + 1),
            )
        return price

    # ---------- 城市 ----------
    def building(self, guild: int, name: str) -> BuildingState:
        row = self.db.execute(
            "SELECT level, money, materials FROM city_buildings WHERE guild_id = ? AND building = ?", (guild, name)
        ).fetchone()
        return BuildingState(BUILDINGS[name], *(row or (0, 0, 0)))

    def bonus(self, guild: int, name: str) -> int:
        return self.building(guild, name).bonus

    def _need(self, guild: int, name: str) -> tuple[int, int]:
        """距離升級還缺的 (金錢, 建材)，不能升級時丟出原因。"""
        state = self.building(guild, name)
        if state.level >= MAX_LEVEL:
            raise TownError(f"{name}已經是最高等級。")
        if name != HALL and state.level >= self.building(guild, HALL).level:
            raise TownError(f"要先把市政廳升到 {state.level + 1} 級，才能繼續升級{name}。")
        money, materials = building_cost(state.level)
        return money - state.money, materials - state.materials

    def _contribute(self, guild: int, user: int, name: str, money: int, materials: int) -> bool:
        """在交易中記錄貢獻，集滿就升級。回傳是否升級。"""
        self.db.execute(
            "INSERT INTO city_buildings (guild_id, building, money, materials) VALUES (?, ?, ?, ?) "
            "ON CONFLICT DO UPDATE SET money = money + excluded.money, materials = materials + excluded.materials",
            (guild, name, money, materials),
        )
        self.db.execute(
            "INSERT INTO city_contributions VALUES (?, ?, ?, ?) "
            "ON CONFLICT DO UPDATE SET money = money + excluded.money, materials = materials + excluded.materials",
            (guild, user, money, materials),
        )
        state = self.building(guild, name)
        if (state.money, state.materials) != building_cost(state.level):
            return False
        self.db.execute(
            "UPDATE city_buildings SET level = level + 1, money = 0, materials = 0 WHERE guild_id = ? AND building = ?", (guild, name)
        )
        return True

    def donate(self, guild: int, user: int, name: str, amount: int) -> tuple[int, bool]:
        """捐款，最多捐到所需金額。回傳 (實際金額, 是否升級)。"""
        amount = min(amount, self._need(guild, name)[0])
        if amount <= 0:
            raise TownError(f"{name}這一級的資金已經足夠，還缺建材，去上工吧。")
        with self.db:
            self.wallet._change(guild, user, -amount, f"城市：捐款給{name}")
            return amount, self._contribute(guild, user, name, amount, 0)

    def work(self, guild: int, user: int, name: str, now: int) -> tuple[int, bool]:
        """上工，產出建材並領工資。回傳 (建材, 是否升級)。"""
        until = self.ready_at(guild, user, "上工")
        if until > now:
            raise TownError(f"太累了，<t:{until}:R> 才能再上工。")
        need = self._need(guild, name)[1]
        if need <= 0:
            raise TownError(f"{name}這一級的建材已經足夠，還缺資金，去捐款吧。")
        made = min(need, WORK_MATERIALS * (100 + self.bonus(guild, "工廠")) // 100)
        with self.db:
            self._cool(guild, user, "上工", now + WORK_COOLDOWN)
            self.wallet._change(guild, user, WORK_WAGE, "城市：上工工資")
            return made, self._contribute(guild, user, name, 0, made)

    def contributors(self, guild: int, limit: int = 10) -> list[tuple[int, int, int]]:
        """貢獻排行，1 份建材以 100 元計算，與升級所需的比例相同。"""
        return self.db.execute(
            "SELECT user_id, money, materials FROM city_contributions WHERE guild_id = ? "
            "ORDER BY money + materials * 100 DESC LIMIT ?", (guild, limit)
        ).fetchall()
