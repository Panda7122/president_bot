"""釣魚、打獵、工作、背包與水族箱的規則和資料存取。"""

from dataclasses import dataclass

from .abilities import Abilities
from .catalog import Area, Catalog, Job, Loot
from .games.casino import rng
from .shop import Items
from .town import Town
from .wallet import UserError, Wallet

SCHEMA = """
CREATE TABLE IF NOT EXISTS bag (
    guild_id INTEGER NOT NULL, user_id INTEGER NOT NULL, item TEXT NOT NULL,
    count INTEGER NOT NULL CHECK (count > 0), PRIMARY KEY (guild_id, user_id, item)
);
CREATE TABLE IF NOT EXISTS aquarium_fish (
    guild_id INTEGER NOT NULL, user_id INTEGER NOT NULL, item TEXT NOT NULL,
    count INTEGER NOT NULL CHECK (count > 0), PRIMARY KEY (guild_id, user_id, item)
);
CREATE TABLE IF NOT EXISTS aquariums (
    guild_id INTEGER NOT NULL, user_id INTEGER NOT NULL, capacity INTEGER NOT NULL,
    earned REAL NOT NULL, updated INTEGER NOT NULL, PRIMARY KEY (guild_id, user_id)
);
CREATE TABLE IF NOT EXISTS workers (
    guild_id INTEGER NOT NULL, user_id INTEGER NOT NULL, times INTEGER NOT NULL, PRIMARY KEY (guild_id, user_id)
);
"""
FISH_COOLDOWN, HUNT_COOLDOWN, WORK_COOLDOWN = 300, 1_800, 3_600
DAY = 86_400
TICKET_PERCENT = 5  # 每天的門票收入占魚價的比例
LUCK_PER_LEVEL = 2  # 耐心每級多抽一次的機率（%）
REACT_PER_LEVEL = 0.1  # 耐心每級多幾秒可以收竿
MAX_HUNT = 95
WORK_EXP = 10
START_CAPACITY = 5
EXPANSIONS = {5: 500, 10: 1_500, 15: 3_000}  # 目前容量：擴建費用，每次多 5 隻


class OutdoorError(UserError):
    pass


@dataclass(frozen=True)
class Tank:
    capacity: int
    fish: dict[Loot, int]
    earned: float  # 還沒領的門票收入

    @property
    def size(self) -> int:
        return sum(self.fish.values())

    @property
    def daily(self) -> float:
        return sum(f.price * n for f, n in self.fish.items()) * TICKET_PERCENT / 100


class Outdoors:
    def __init__(self, wallet: Wallet, catalog: Catalog):
        self.wallet, self.db, self.catalog = wallet, wallet.db, catalog
        self.db.executescript(SCHEMA)
        self.town = Town(wallet)  # 共用冷卻時間
        self.items = Items(wallet, catalog)
        self.abilities = Abilities(wallet)

    # ---------- 取得 ----------
    def _start(self, guild: int, user: int, key: str, seconds: int, now: int, text: str) -> None:
        """檢查並開始冷卻，必須在交易中呼叫。"""
        until = self.town.ready_at(guild, user, key)
        if now < until:
            raise OutdoorError(f"{text}，<t:{until}:R> 可以再來。")
        self.town._cool(guild, user, key, now + seconds)

    def _pick(self, area: str | None) -> Loot:
        items = [x for x in self.catalog.loot.values() if x.area == area]
        return rng.choices(items, [x.weight for x in items])[0]

    def cast(self, guild: int, user: int, now: int) -> None:
        with self.db:
            self._start(guild, user, "釣魚", FISH_COOLDOWN, now, "剛釣過魚，讓魚休息一下")

    def catch(self, guild: int, user: int) -> tuple[Loot, str]:
        """回傳 (魚, 能力經驗的說明)。"""
        lucky = rng.random() * 100 < LUCK_PER_LEVEL * self.abilities.level(guild, user, "耐心")
        with self.db:
            bait = self.items._spend_best(guild, user, "bait")
            fish = max((self._pick(None) for _ in range((bait.power if bait else 1) + lucky)), key=lambda x: x.price)
            self._put("bag", guild, user, fish.id, 1)
            return fish, self.abilities._train(guild, user, "耐心", 3)

    def hunt_rate(self, guild: int, user: int, area: Area) -> int:
        """力量與潛行每 2 級增加 1% 成功率。清單設定的成功率本來就比上限高時不會降低。"""
        levels = self.abilities.level(guild, user, "力量") + self.abilities.level(guild, user, "潛行")
        return max(area.success, min(MAX_HUNT, area.success + levels // 2))

    def hunt(self, guild: int, user: int, area: Area, now: int) -> tuple[Loot | None, int, str]:
        """回傳 (獵物, 醫藥費, 能力經驗的說明)，失敗時獵物為 None。"""
        rate = self.hunt_rate(guild, user, area)
        with self.db:
            self._start(guild, user, "打獵", HUNT_COOLDOWN, now, "剛打完獵，還在休息")
            success = rng.random() * 100 < rate
            notes = [self.abilities._train(guild, user, name, 6 if success else 3) for name in ("力量", "潛行")]
            note = "\n".join(filter(None, notes))
            if success:
                animal = self._pick(area.name)
                self._put("bag", guild, user, animal.id, 1)
                return animal, 0, note
            self.wallet._ensure(guild, user)
            cost = min(area.injury, self.wallet._balance(guild, user))
            if cost:
                self.wallet._change(guild, user, -cost, "打獵：醫藥費")
            return None, cost, note

    def refresh(self, guild: int, user: int) -> None:
        """清除釣魚與打獵的冷卻，必須在交易中呼叫。"""
        for key in ("釣魚", "打獵"):
            self.town._cool(guild, user, key, 0)

    # ---------- 工作 ----------
    def worked(self, guild: int, user: int) -> int:
        row = self.db.execute("SELECT times FROM workers WHERE guild_id = ? AND user_id = ?", (guild, user)).fetchone()
        return row[0] if row else 0

    def work(self, guild: int, user: int, job: Job, now: int) -> tuple[int, str]:
        """回傳 (薪水, 能力經驗的說明)。"""
        times = self.worked(guild, user)
        if times < job.need:
            raise OutdoorError(f"{job.name}需要先工作 {job.need} 次，目前 {times} 次。")
        wage = max(1, round(job.wage * rng.uniform(0.9, 1.1)))
        with self.db:
            self._start(guild, user, "工作", WORK_COOLDOWN, now, "剛下班，休息一下")
            self.wallet._change(guild, user, wage, f"工作：{job.name}")
            self.db.execute("INSERT INTO workers VALUES (?, ?, 1) ON CONFLICT DO UPDATE SET times = times + 1", (guild, user))
            return wage, self.abilities._train(guild, user, job.train, WORK_EXP) if job.train else ""

    # ---------- 背包 ----------
    def _items(self, table: str, guild: int, user: int) -> dict[Loot, int]:
        """不含已經從清單移除的東西，依賣價由高到低。"""
        rows = self.db.execute(f"SELECT item, count FROM {table} WHERE guild_id = ? AND user_id = ?", (guild, user))
        found = {self.catalog.loot[item]: n for item, n in rows if item in self.catalog.loot}
        return dict(sorted(found.items(), key=lambda x: -x[0].price))

    def _put(self, table: str, guild: int, user: int, item: str, n: int) -> None:
        """增加 n 個，n 可以是負數，剛好用完時刪除。"""
        where = (guild, user, item)
        row = self.db.execute(f"SELECT count FROM {table} WHERE guild_id = ? AND user_id = ? AND item = ?", where).fetchone()
        total = (row[0] if row else 0) + n
        if total:
            self.db.execute(f"INSERT OR REPLACE INTO {table} VALUES (?, ?, ?, ?)", (*where, total))
        else:
            self.db.execute(f"DELETE FROM {table} WHERE guild_id = ? AND user_id = ? AND item = ?", where)

    def bag(self, guild: int, user: int) -> dict[Loot, int]:
        return self._items("bag", guild, user)

    def sell(self, guild: int, user: int, item: str | None = None) -> tuple[int, int]:
        """賣掉一種的全部數量，item 為 None 時賣掉整個背包。回傳 (數量, 金額)。"""
        sold = {x: n for x, n in self.bag(guild, user).items() if item in (None, x.id)}
        if not sold:
            raise OutdoorError("背包裡沒有可以賣的東西。")
        money = sum(x.price * n for x, n in sold.items())
        with self.db:
            for x, n in sold.items():
                self._put("bag", guild, user, x.id, -n)
            if money:
                self.wallet._change(guild, user, money, "賣出漁獲與獵物")
        return sum(sold.values()), money

    # ---------- 水族箱 ----------
    def tank(self, guild: int, user: int, now: int) -> Tank:
        capacity, earned, updated = self.db.execute(
            "SELECT capacity, earned, updated FROM aquariums WHERE guild_id = ? AND user_id = ?", (guild, user)
        ).fetchone() or (START_CAPACITY, 0.0, now)
        tank = Tank(capacity, self._items("aquarium_fish", guild, user), earned)
        # 最多累積一天的收入；撈出魚使上限變低時，已經累積的不會消失
        total = min(tank.daily, earned + tank.daily * max(0, now - updated) / DAY)
        return Tank(capacity, tank.fish, max(earned, total))

    def _save_tank(self, guild: int, user: int, capacity: int, earned: float, now: int) -> None:
        self.db.execute("INSERT OR REPLACE INTO aquariums VALUES (?, ?, ?, ?, ?)", (guild, user, capacity, earned, now))

    def stock(self, guild: int, user: int, item: str, now: int) -> tuple[Loot, int]:
        """把背包裡這種魚盡量放進水族箱，回傳 (魚, 數量)。"""
        fish, tank = self.catalog.loot.get(item), self.tank(guild, user, now)
        held = self.bag(guild, user).get(fish, 0)
        if not held or not fish.tank:
            raise OutdoorError("背包裡沒有這種魚。")
        n = min(held, tank.capacity - tank.size)
        if n <= 0:
            raise OutdoorError("水族箱滿了，先擴建或撈出一些魚。")
        with self.db:
            self._save_tank(guild, user, tank.capacity, tank.earned, now)
            self._put("bag", guild, user, item, -n)
            self._put("aquarium_fish", guild, user, item, n)
        return fish, n

    def scoop(self, guild: int, user: int, item: str, now: int) -> Loot:
        """撈出一隻放回背包。"""
        fish, tank = self.catalog.loot.get(item), self.tank(guild, user, now)
        if not tank.fish.get(fish):
            raise OutdoorError("水族箱裡沒有這種魚。")
        with self.db:
            self._save_tank(guild, user, tank.capacity, tank.earned, now)
            self._put("aquarium_fish", guild, user, item, -1)
            self._put("bag", guild, user, item, 1)
        return fish

    def collect(self, guild: int, user: int, now: int) -> int:
        """領取門票收入，不足 1 元的部分留著。"""
        tank = self.tank(guild, user, now)
        money = int(tank.earned)
        if not money:
            raise OutdoorError("目前沒有門票收入可以領。")
        with self.db:
            self._save_tank(guild, user, tank.capacity, tank.earned - money, now)
            self.wallet._change(guild, user, money, "水族箱門票")
        return money

    def expand(self, guild: int, user: int, now: int) -> int:
        tank = self.tank(guild, user, now)
        price = EXPANSIONS.get(tank.capacity)
        if price is None:
            raise OutdoorError("水族箱已經擴建到最大了。")
        with self.db:
            self.wallet._change(guild, user, -price, "擴建水族箱")
            self._save_tank(guild, user, tank.capacity + 5, tank.earned, now)
        return price
