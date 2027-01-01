"""寵物的狀態、照顧、死亡與拍賣規則。狀態依經過的時間計算，死亡由 reap() 定期處理。"""

import math
import random
from dataclasses import dataclass, replace
from datetime import datetime
from functools import lru_cache

from .catalog import Catalog, Equipment, Food, Illness, Property, Species, Stage, Treatment
from .estate import Estate, Holding
from .games.casino import rng
from .graves import Graves
from .wallet import TAIPEI, UserError, Wallet
from .weather import LIVE, TAIPEI_CITY

SCHEMA = """
CREATE TABLE IF NOT EXISTS owned_pets (
    id INTEGER PRIMARY KEY AUTOINCREMENT, guild_id INTEGER NOT NULL, user_id INTEGER NOT NULL,
    species TEXT NOT NULL, name TEXT NOT NULL, exp INTEGER NOT NULL DEFAULT 0,
    satiety REAL NOT NULL, mood REAL NOT NULL, health REAL NOT NULL, clean REAL NOT NULL,
    arrived INTEGER NOT NULL, updated INTEGER NOT NULL, seen INTEGER NOT NULL, played INTEGER NOT NULL DEFAULT 0, warned INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS pet_equipment (
    pet_id INTEGER NOT NULL, item TEXT NOT NULL, power INTEGER NOT NULL, expires INTEGER NOT NULL, PRIMARY KEY (pet_id, item)
);
CREATE TABLE IF NOT EXISTS pet_medical (
    pet_id INTEGER PRIMARY KEY, illness TEXT NOT NULL DEFAULT '', since INTEGER NOT NULL DEFAULT 0, vaccine INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS pet_owner ON owned_pets (guild_id, user_id);
CREATE TABLE IF NOT EXISTS pet_clock (id INTEGER PRIMARY KEY CHECK (id = 1), at INTEGER NOT NULL);
"""
COLUMNS = "id, guild_id, user_id, species, name, exp, satiety, mood, health, clean, arrived, updated, seen, played, warned"
HEALTHY = 30  # 飽食度、心情與健康都達到這個數字才會成長
FULL = 95
PLAY_MOOD, PLAY_EXP, PLAY_SATIETY, PLAY_COOLDOWN = 25, 10, 5, 1_800
RECOVER_PER_HOUR = 5
WORRY, CRITICAL = 70, 35  # 健康低於這些數字時提醒主人
STEP = 600  # 每幾秒計算一次健康
OFFLINE = 900  # 機器人停止超過這段時間，寵物的時間就跟著暫停
MIN_FEE = 100
FAIL_HURT = 15  # 治療失敗但沒有死亡時減少的健康
SICK_PER_DAY = 1.5  # 每天生病的機率（%），環境髒、健康差時提高，打預防針時降低
SICK_HOURS = 72  # 清潔度歸零後撐多久
CLEAN_COST = 50
SETTLE = 6 * 3_600  # 剛到家的適應期，溫度與濕度不會造成傷害，讓主人有時間買設備
EXPIRE_SOON = 12 * 3_600
MAX_PETS = 3  # 沒有房子時
MAX_NAME = 12
# 各月份的平均氣溫，參考台北
HUMIDITY = 77  # 平均濕度
MONTHLY = (16, 17, 19, 23, 26, 28, 30, 30, 28, 25, 22, 18)
AUCTION_START, AUCTION_STEP = 30, 5  # 起標價與每次加價占寵物價格的比例


class PetError(UserError):
    pass


def level_exp(level: int) -> int:
    """升到 level 級所需的累計經驗。"""
    return 20 * level * (level - 1)


def wan(amount: int) -> str:
    return f"{amount / 10_000:g} 萬元" if amount >= 10_000 else f"{amount:,} 元"


# ---------- 天氣 ----------
@lru_cache(64)
def _day(ordinal: int) -> tuple[float, float]:
    dice = random.Random(f"weather-{ordinal}")
    return MONTHLY[datetime.fromordinal(ordinal).month - 1] + dice.uniform(-3, 3), HUMIDITY + dice.uniform(-10, 10)


def climate(now: float, home: Property | None = None, steady: float = 0) -> tuple[float, float]:
    """某個住處的 (溫度, 濕度)，沒有房子時就是台北室外，隨時間連續變化。

    steady 是飼養箱減少的變化幅度（%）。優先用住處當地的即時天氣，其次是台北的即時天氣加上住處的差異，都沒有時才用模擬的。
    """
    swing = (home.swing if home else 100) * (100 - steady) / 100
    if home and home.spot and (found := LIVE.at(home.spot, now, swing)):
        return found
    if found := LIVE.at(TAIPEI_CITY, now, swing):
        return _shift(*found, home)
    return _simulated(now, home, swing)


def _shift(degree: float, damp: float, home: Property | None) -> tuple[float, float]:
    """從台北的天氣推算住處的。"""
    if home:
        warm = max(0.0, min(1.0, (degree - MONTHLY[0]) / (max(MONTHLY) - MONTHLY[0])))  # 0 是冬天，1 是夏天
        degree, damp = degree + home.winter + (home.summer - home.winter) * warm, damp + home.humid
    return degree, max(5.0, min(100.0, damp))


def _simulated(now: float, home: Property | None, swing: float) -> tuple[float, float]:
    """下午 3 點最熱也最乾，凌晨 3 點最冷也最潮濕；每天的平均值不同，同一時間的結果固定。"""
    moment = datetime.fromtimestamp(now, TAIPEI)
    hour = moment.hour + moment.minute / 60 + moment.second / 3600
    today, wave = moment.toordinal(), math.sin((hour - 9) * math.pi / 12)
    (t1, h1), (t2, h2) = _day(today), _day(today + 1)
    degree, damp = t1 + (t2 - t1) * hour / 24, h1 + (h2 - h1) * hour / 24
    wave *= swing / 100
    degree, damp = _shift(degree, damp, home)
    return degree + 3 * wave, max(5.0, min(100.0, damp - 8 * wave))


@dataclass(frozen=True)
class Gear:
    """裝在一隻寵物家裡的設備。"""

    item: Equipment
    power: int
    expires: int


@dataclass(frozen=True)
class Pet:
    id: int
    guild: int
    user: int
    species: Species
    name: str
    exp: int
    satiety: float
    mood: float
    health: float
    clean: float
    arrived: int
    updated: int
    seen: int
    played: int
    warned: int  # 上次提醒時有幾個問題
    gear: tuple[Gear, ...] = ()
    now: int = 0
    home: Property | None = None
    illness: Illness | None = None
    ill_since: int = 0
    vaccine: int = 0  # 預防針的有效期限
    cause: str = ""  # 死因，活著時為空字串

    @property
    def level(self) -> int:
        level = 1
        while self.exp >= level_exp(level + 1):
            level += 1
        return level

    @property
    def stage(self) -> Stage:
        return self.species.stage(self.level)

    @property
    def healthy(self) -> bool:
        return not self.illness and min(self.satiety, self.mood, self.health) >= HEALTHY

    @property
    def lonely_at(self) -> int | None:
        """最晚什麼時候要來看牠。"""
        return self.seen + int(self.species.lonely * 3600) if self.species.lonely else None

    def working(self, kind: str, now: float) -> list[Gear]:
        return [g for g in self.gear if g.item.type == kind and g.expires > now]

    @property
    def boredom(self) -> float:
        """玩具讓心情下降變慢，有多種時只算效果最好的；住處也有影響。"""
        toy = max((g.item.power for g in self.working("toy", self.now)), default=0)
        return self.species.boredom * (100 - toy) / 100 * (100 - (self.home.mood if self.home else 0)) / 100

    def environment(self, now: float | None = None) -> tuple[float, float]:
        """飼養環境的 (溫度, 濕度)。加溫會讓空氣變乾，每度減少 1% 濕度。"""
        now = self.now if now is None else now
        auto = bool(self.working("controller", now))

        def apply(value: float, suited: tuple[float, float] | None, up: str, down: str) -> float:
            raising, lowering = self.working(up, now), self.working(down, now)
            if not auto or not suited:
                return value + sum(g.power for g in raising) - sum(g.power for g in lowering)
            need = sum(suited) / 2 - value
            return value + max(-sum(g.item.power for g in lowering), min(sum(g.item.power for g in raising), need))

        outside, damp = climate(now, self.home, max((g.item.power for g in self.working("box", now)), default=0))
        degree = apply(outside, self.species.temp, "heat", "cool")
        return degree, max(5.0, min(100.0, apply(damp - max(0.0, degree - outside), self.species.humid, "humid", "dry")))

    def forecast(self) -> tuple[tuple[float, float], tuple[float, float]]:
        """設備不變時，未來 24 小時的 (最低溫, 最高溫), (最低濕度, 最高濕度)。"""
        degrees, damps = zip(*(self.environment(self.now + h * 3600) for h in range(25)))
        return (min(degrees), max(degrees)), (min(damps), max(damps))

    @property
    def settling(self) -> bool:
        return self.now < self.arrived + SETTLE

    @property
    def sick_rate(self) -> float:
        """每天生病的機率（%）。"""
        rate = SICK_PER_DAY * (3 if self.clean < HEALTHY else 1) * (2 if self.health < WORRY else 1)
        return rate * (0.3 if self.vaccine > self.now else 1)

    def fee(self, treatment: Treatment) -> int:
        return max(MIN_FEE, round(self.species.price * treatment.percent / 100))

    def odds(self, treatment: Treatment) -> tuple[int, int]:
        """(成功率, 失敗時的死亡率)。健康低於 80 時越虛弱越危險；本來就沒有風險的治療不受影響。"""
        weak = max(0, 80 - round(self.health)) // 4
        success = treatment.success if treatment.success == 100 else max(5, treatment.success - weak)
        return success, min(95, treatment.danger + 2 * weak) if treatment.danger else 0

    def worries(self) -> list[str]:
        """需要提醒主人的事。"""
        found = [f"健康只剩 {self.health:.0f}，隨時可能死亡"] if self.health < CRITICAL else []
        if self.illness:
            found.append(f"得了{self.illness.name}，不治療會死，快看獸醫")
        if self.satiety <= 0:
            found.append("餓壞了，快餵牠吃東西")
        if self.species.sad and self.mood <= 0:
            found.append("心情低落到谷底，快陪牠玩")
        if self.clean <= 0:
            found.append("環境太髒，快要生病了，快清理")
        degree, damp = self.environment()
        # 適應期內就先提醒要買設備；之後短暫超出範圍不用吵主人，健康變差才提醒
        if self.settling or self.health < WORRY:
            if self.species.temp and not self.species.temp[0] <= degree <= self.species.temp[1]:
                low, high = self.species.temp
                found.append(f"環境 {degree:.0f}°C 太{'冷' if degree < low else '熱'}了，需要 {low:g} 到 {high:g}°C")
            if self.species.humid and not self.species.humid[0] <= damp <= self.species.humid[1]:
                low, high = self.species.humid
                found.append(f"濕度 {damp:.0f}% 太{'乾' if damp < low else '潮濕'}了，需要 {low:g} 到 {high:g}%")
        found += [
            f"{g.item.name}{'壞了' if g.expires <= self.now else '快壞了'}，該換新的" for g in self.gear if g.expires - self.now < EXPIRE_SOON
        ]
        if self.lonely_at and self.lonely_at - self.now < self.species.lonely * 900:  # 剩下不到四分之一的時間
            found.append(f"很久沒有人看牠，撐不過 <t:{self.lonely_at}:R>")
        return found


def simulate(pet: Pet, now: int) -> Pet:
    """從上次照顧到現在，計算各項狀態，或是死因。"""
    s, t, health, cause = pet.species, pet.updated, pet.health, ""
    satiety, mood, clean, boredom = pet.satiety, pet.mood, pet.clean, replace(pet, now=pet.updated).boredom
    while t < now and not cause:
        step = min(STEP, now - t)
        t += step
        hours = (t - pet.updated) / 3600
        satiety, mood = max(0.0, pet.satiety - hours * s.hunger), max(0.0, pet.mood - hours * boredom)
        clean = max(0.0, pet.clean - hours * s.mess)
        drains = {}
        if satiety <= 0:
            drains["餓死了"] = 100 / s.starve
        if pet.illness and t > pet.ill_since:
            drains[f"死於{pet.illness.name}"] = 100 / pet.illness.hours
        if s.sad and mood <= 0:
            drains["沒有人陪，憂鬱而死"] = 100 / s.sad
        if clean <= 0:
            drains["環境太髒，病死了"] = 100 / SICK_HOURS
        if (s.temp or s.humid) and t >= pet.arrived + SETTLE:
            # 差越多越快，最多兩倍
            degree, damp = pet.environment(t)
            for value, suited, hours_left, scale, low, high in (
                (degree, s.temp, s.temp_hours, 5, "冷死了", "熱死了"),
                (damp, s.humid, s.humid_hours, 20, "空氣太乾，脫皮失敗而死", "太潮濕，呼吸道感染而死"),
            ):
                off = max(suited[0] - value, value - suited[1]) if suited else 0
                if off > 0:
                    drains[low if value < suited[0] else high] = 100 / hours_left * min(2, 1 + off / scale)
        health = min(100.0, health + (-sum(drains.values()) if drains else RECOVER_PER_HOUR) * step / 3600)
        if s.lonely and t >= pet.seen + s.lonely * 3600:
            cause = "太久沒有人看牠，暴斃了"
        elif health <= 1e-6:  # 避免小數誤差
            cause = max(drains, key=drains.get)
    return replace(pet, satiety=satiety, mood=mood, clean=clean, health=max(0.0, health), now=now, cause=cause)


def clean_name(text: str) -> str:
    name = " ".join(text.split())
    if not 1 <= len(name) <= MAX_NAME:
        raise PetError(f"名字必須是 1 到 {MAX_NAME} 個字。")
    return name


class Pets:
    def __init__(self, wallet: Wallet, catalog: Catalog):
        self.wallet, self.db, self.catalog = wallet, wallet.db, catalog
        self.db.executescript(SCHEMA)
        self.estate, self.graves = Estate(wallet, catalog), Graves(wallet, catalog)

    def find(self, text: str) -> Species:
        text = text.strip()
        species = self.catalog.pets.get(text) or next((p for p in self.catalog.pets.values() if p.name == text), None)
        if species is None:
            raise PetError("沒有這種寵物，請從選單中選擇。")
        return species

    # ---------- 查詢 ----------
    def _load(self, now: int, where: str, *values) -> list[Pet]:
        """已經從清單移除的種類會略過，時間也不會影響牠們。"""
        found, homes = [], {}
        for row in self.db.execute(f"SELECT {COLUMNS} FROM owned_pets WHERE {where} ORDER BY id", values):
            if row[3] in self.catalog.pets:
                pet = Pet(*row[:3], self.catalog.pets[row[3]], *row[4:14], row[14], self._gear(row[0]))
                if row[1:3] not in homes:
                    homes[row[1:3]] = self.estate.home(*row[1:3])
                found.append(simulate(replace(pet, home=homes[row[1:3]], **self._medical(row[0])), now))
        return found

    def _gear(self, pet_id: int) -> tuple[Gear, ...]:
        rows = self.db.execute("SELECT item, power, expires FROM pet_equipment WHERE pet_id = ?", (pet_id,))
        return tuple(Gear(self.catalog.equipment[item], n, until) for item, n, until in rows if item in self.catalog.equipment)

    def _medical(self, pet_id: int) -> dict:
        row = self.db.execute("SELECT illness, since, vaccine FROM pet_medical WHERE pet_id = ?", (pet_id,)).fetchone() or ("", 0, 0)
        return {"illness": self.catalog.illnesses.get(row[0]), "ill_since": row[1], "vaccine": row[2]}

    def _write_medical(self, pet_id: int, illness: Illness | None, since: int, vaccine: int) -> None:
        self.db.execute("INSERT OR REPLACE INTO pet_medical VALUES (?, ?, ?, ?)", (pet_id, illness.id if illness else "", since, vaccine))

    def of(self, guild: int, user: int, now: int) -> list[Pet]:
        """還活著的寵物。"""
        return [p for p in self._load(now, "guild_id = ? AND user_id = ?", guild, user) if not p.cause]

    def need(self, guild: int, user: int, now: int, pet_id: int | None = None) -> Pet:
        """取得自己的一隻寵物，不指定時為最早養的。"""
        pets = self._load(now, "guild_id = ? AND user_id = ?", guild, user)
        if pet_id is not None:
            pets = [p for p in pets if p.id == pet_id]
        if alive := next((p for p in pets if not p.cause), None):
            return alive
        if pets:
            raise PetError(f"{pets[0].name}{pets[0].cause}……")
        raise PetError("你還沒有寵物，可以用 `/寵物 領養`，或等大廳出現拍賣。" if pet_id is None else "這隻寵物已經不在了。")

    # ---------- 取得與離開 ----------
    def check_room(self, guild: int, user: int) -> None:
        n = self.db.execute("SELECT COUNT(*) FROM owned_pets WHERE guild_id = ? AND user_id = ?", (guild, user)).fetchone()[0]
        home = self.estate.home(guild, user)
        limit = home.pets if home else MAX_PETS
        if n >= limit:
            raise PetError(f"{home.name if home else '沒有房子時'}最多養 {limit} 隻寵物，可以搬到更大的房子。")

    def _insert(self, guild: int, user: int, species: Species, name: str, now: int) -> int:
        return self.db.execute(
            "INSERT INTO owned_pets (guild_id, user_id, species, name, satiety, mood, health, clean, arrived, updated, seen) "
            "VALUES (?, ?, ?, ?, 70, 70, 100, 100, ?, ?, ?)", (guild, user, species.id, name, now, now, now)
        ).lastrowid

    def _remove(self, pet_id: int) -> None:
        for table in ("pet_equipment", "pet_medical"):
            self.db.execute(f"DELETE FROM {table} WHERE pet_id = ?", (pet_id,))
        self.db.execute("DELETE FROM owned_pets WHERE id = ?", (pet_id,))

    def _bury(self, pet: Pet, cause: str) -> None:
        """過世的寵物搬進靈骨塔。"""
        self.graves._bury(pet.guild, pet.user, pet.species.id, pet.name, pet.level, cause, pet.arrived, pet.now)
        self._remove(pet.id)

    def adopt(self, guild: int, user: int, species: Species, name: str, now: int) -> int:
        name = clean_name(name)
        self.check_room(guild, user)
        with self.db:
            if species.price:
                self.wallet._change(guild, user, -species.price, f"領養{species.name}")
            return self._insert(guild, user, species, name, now)

    def release(self, guild: int, user: int, name: str) -> None:
        """放生，必須輸入正確的名字以免誤按。"""
        rows = self.db.execute("SELECT id, name FROM owned_pets WHERE guild_id = ? AND user_id = ? ORDER BY id", (guild, user)).fetchall()
        if not rows:
            raise PetError("你還沒有寵物。")
        found = next((i for i, other in rows if other == " ".join(name.split())), None)
        if found is None:
            raise PetError(f"名字不對，請輸入「{'」或「'.join(n for _, n in rows)}」確認放生。")
        with self.db:
            self._remove(found)

    # ---------- 照顧 ----------
    def _save(self, pet: Pet, exp: int = 0, **changes) -> int:
        """儲存照顧後的狀態，回傳獲得的經驗。照顧前的狀態太差時不會成長。"""
        gained = exp if pet.healthy else 0
        new = replace(pet, **changes)
        self.db.execute(
            "UPDATE owned_pets SET satiety = ?, mood = ?, health = ?, clean = ?, played = ?, exp = exp + ?, updated = ?, seen = ? WHERE id = ?",
            (min(100, new.satiety), min(100, new.mood), new.health, new.clean, new.played, gained, pet.now, pet.now, pet.id),
        )
        return gained

    def visit(self, pet: Pet) -> None:
        """主人來看牠。"""
        with self.db:
            self._save(pet)

    def foods(self, species: Species) -> list[Food]:
        return [f for f in self.catalog.foods.values() if not species.foods or f.name in species.foods]

    def feed(self, pet: Pet, food: Food) -> int:
        if food not in self.foods(pet.species):
            raise PetError(f"{pet.name}不吃{food.name}。")
        if pet.satiety >= FULL:
            raise PetError(f"{pet.name}已經很飽，吃不下了。")
        gained = min(100 - pet.satiety, food.satiety)
        with self.db:
            if food.price:
                self.wallet._change(pet.guild, pet.user, -food.price, f"寵物：{food.name}")
            return self._save(pet, round(gained / 4), satiety=pet.satiety + food.satiety, mood=pet.mood + food.mood)

    def play(self, pet: Pet) -> int:
        if pet.now < pet.played + PLAY_COOLDOWN:
            raise PetError(f"{pet.name}玩累了，<t:{pet.played + PLAY_COOLDOWN}:R> 再陪牠玩。")
        if pet.satiety < PLAY_SATIETY:
            raise PetError(f"{pet.name}餓到沒力氣玩，先餵牠吃東西吧。")
        with self.db:
            return self._save(pet, PLAY_EXP, satiety=pet.satiety - PLAY_SATIETY, mood=pet.mood + PLAY_MOOD, played=pet.now)

    def tidy(self, pet: Pet) -> int:
        if pet.clean >= FULL:
            raise PetError("環境已經很乾淨了。")
        with self.db:
            self.wallet._change(pet.guild, pet.user, -CLEAN_COST, "寵物：清理環境")
            return self._save(pet, round((100 - pet.clean) / 20), clean=100.0)

    def equip(self, pet: Pet, item: Equipment) -> None:
        """購買設備，已經有的會延長壽命。新設備需要再調整強度。"""
        if not item.fits(pet.species):
            raise PetError(f"{pet.name}用不到{item.name}。")
        old = next((g for g in pet.gear if g.item == item), None)
        expires = max(pet.now, old.expires if old else 0) + item.days * 86_400
        with self.db:
            if item.price:
                self.wallet._change(pet.guild, pet.user, -item.price, f"寵物：{item.name}")
            self._save(pet)  # 先結算到現在，新設備不會影響過去
            self.db.execute("INSERT OR REPLACE INTO pet_equipment VALUES (?, ?, ?, ?)", (pet.id, item.id, old.power if old else 0, expires))

    def adjust(self, pet: Pet, item: Equipment, change: int) -> int:
        """調整設備的強度，回傳調整後的數字。"""
        old = next((g for g in pet.gear if g.item == item), None)
        if old is None:
            raise PetError(f"還沒有買{item.name}。")
        power = max(0, min(item.power, old.power + change))
        with self.db:
            self._save(pet)
            self.db.execute("UPDATE pet_equipment SET power = ? WHERE pet_id = ? AND item = ?", (power, pet.id, item.id))
        return power

    def treatments(self, pet: Pet) -> list[Treatment]:
        """現在可以做的治療。"""
        return [
            x for x in self.catalog.treatments.values()
            if (x.type == "checkup" and pet.health < 100) or (x.type == "vaccine" and pet.vaccine <= pet.now)
            or (x.type == "cure" and pet.illness and pet.illness.id in x.cures)
        ]

    def treat(self, pet: Pet, treatment: Treatment) -> str:
        """看獸醫，回傳 success、fail 或 death。沒有成功也不退費。"""
        if treatment not in self.treatments(pet):
            raise PetError(f"{pet.name}現在不需要{treatment.name}。")
        success, danger = pet.odds(treatment)
        passed = rng.randrange(100) < success
        died = not passed and rng.randrange(100) < danger
        with self.db:
            self.wallet._change(pet.guild, pet.user, -pet.fee(treatment), f"獸醫：{treatment.name}")
            if died:
                self._bury(pet, f"{treatment.name}失敗，沒有再醒來")
                return "death"
            if not passed:
                self._save(pet, health=max(1.0, pet.health - FAIL_HURT))
                return "fail"
            self._save(pet, health=100.0 if treatment.type == "checkup" else pet.health)
            if treatment.type == "cure":
                self._write_medical(pet.id, None, 0, pet.vaccine)
            elif treatment.type == "vaccine":
                self._write_medical(pet.id, pet.illness, pet.ill_since, pet.now + treatment.days * 86_400)
        return "success"

    def infect(self, now: int, seconds: float) -> None:
        """隨機讓寵物生病，seconds 是距離上次檢查的時間。"""
        with self.db:
            for pet in self._load(now, "1 = 1"):
                if pet.illness or pet.cause or pet.settling or rng.random() * 100 >= pet.sick_rate * seconds / 86_400:
                    continue
                pool = [x for x in self.catalog.illnesses.values() if x.weight and (not x.pets or pet.species.id in x.pets)]
                if pool:
                    self._write_medical(pet.id, rng.choices(pool, [x.weight for x in pool])[0], now, pet.vaccine)

    def rename(self, pet: Pet, name: str) -> str:
        name = clean_name(name)
        with self.db:
            self.db.execute("UPDATE owned_pets SET name = ? WHERE id = ?", (name, pet.id))
        return name

    # ---------- 住處 ----------
    def _settle(self, guild: int, user: int, now: int) -> None:
        """環境改變前先把寵物的狀態結算到現在，必須在交易中呼叫。不算主人來看牠。"""
        for pet in self._load(now, "guild_id = ? AND user_id = ?", guild, user):
            if pet.cause:
                raise PetError(f"{pet.name}{pet.cause}……請過幾分鐘再搬家。")
            self.db.execute(
                "UPDATE owned_pets SET satiety = ?, mood = ?, health = ?, clean = ?, updated = ? WHERE id = ?",
                (pet.satiety, pet.mood, pet.health, pet.clean, now, pet.id),
            )

    def buy_home(self, guild: int, user: int, place: Property, now: int) -> None:
        with self.db:
            self._settle(guild, user, now)
            self.estate._buy(guild, user, place)

    def rent_home(self, guild: int, user: int, place: Property, now: int) -> None:
        with self.db:
            self._settle(guild, user, now)
            self.estate._rent(guild, user, place, now)

    def leave_home(self, guild: int, user: int, place: Property, now: int) -> int:
        with self.db:
            self._settle(guild, user, now)
            return self.estate._leave(guild, user, place)

    def move(self, guild: int, user: int, place: Property, now: int) -> Holding:
        held = self.estate.need(guild, user, place)
        with self.db:
            self._settle(guild, user, now)
            self.estate._move(guild, user, place)
        return held

    def collect_rent(self, now: int) -> list[tuple[int, int, str]]:
        """扣到期的租金，付不出來就退租。在 reap() 之後呼叫，回傳要通知的 (伺服器, 使用者, 文字)。"""
        notices = []
        with self.db:
            for guild, user, place in self.estate.due(now):
                if self.estate._charge(guild, user, place, now):
                    continue
                self._settle(guild, user, now)
                self.estate._leave(guild, user, place)
                new = self.estate.home(guild, user)
                notices.append((guild, user, f"🏚️ 付不出{place.name}的租金，已經被退租。" + (f"目前搬到{new.name}。" if new else "寵物現在和室外一樣，請注意溫度。")))
            for guild, user, place, until in self.estate._short(now):
                notices.append((guild, user, f"💸 {place.name}的租金 {place.rent:,} 元會在 <t:{until}:R> 扣款，你的餘額不足，付不出來會被退租。"))
        return notices

    # ---------- 定期檢查 ----------
    def resume(self, now: int) -> int:
        """機器人停止期間寵物與房租的時間也暫停，回傳暫停的秒數。啟動時呼叫一次。"""
        row = self.db.execute("SELECT at FROM pet_clock").fetchone()
        gap = now - row[0] if row else 0
        if gap <= OFFLINE:
            return 0
        with self.db:
            self.db.execute(
                "UPDATE owned_pets SET updated = MIN(?, updated + ?), seen = MIN(?, seen + ?), arrived = MIN(?, arrived + ?)", (now, gap) * 3
            )
            self.db.execute("UPDATE pet_equipment SET expires = expires + ?", (gap,))
            self.db.execute("UPDATE pet_medical SET since = MIN(?, since + ?), vaccine = vaccine + ?", (now, gap, gap))
            self.db.execute("UPDATE estates SET paid_until = paid_until + ? WHERE rented = 1", (gap,))
            self.db.execute("UPDATE pet_clock SET at = ?", (now,))
        return gap

    def reap(self, now: int) -> tuple[list[Pet], list[Pet]]:
        """移除死掉的寵物，回傳 (死掉的, 需要提醒主人的)。問題變多時才提醒，不會一直重複。"""
        dead, worried = [], []
        with self.db:
            for pet in self._load(now, "1 = 1"):
                if pet.cause:
                    dead.append(pet)
                    self._bury(pet, pet.cause)
                elif (n := len(pet.worries())) != pet.warned:
                    self.db.execute("UPDATE owned_pets SET warned = ? WHERE id = ?", (n, pet.id))
                    if n > pet.warned:
                        worried.append(pet)
            self.db.execute("INSERT OR REPLACE INTO pet_clock VALUES (1, ?)", (now,))
        return dead, worried


class Auction:
    """競標一隻寵物。出價會先扣款，被超過時立刻退還；機器人中斷時由錢包在啟動時退還。"""

    SECONDS, EXTEND = 300, 30

    def __init__(self, pets: Pets, guild: int, species: Species, now: int):
        self.pets, self.guild, self.species = pets, guild, species
        self.until = now + self.SECONDS
        self.price, self.leader, self.bet = 0, None, None
        self.history: list[tuple[int, int]] = []

    @staticmethod
    def _round(amount: int) -> int:
        return max(1, -(-amount // 100) * 100)  # 進位到百元

    @property
    def minimum(self) -> int:
        if self.leader is None:
            return self._round(self.species.price * AUCTION_START // 100)
        return self.price + self._round(self.species.price * AUCTION_STEP // 100)

    def bid(self, user: int, amount: int, now: float) -> None:
        if now >= self.until:
            raise PetError("拍賣已經結束了。")
        if amount < self.minimum:
            raise PetError(f"出價太低，目前至少要 {wan(self.minimum)}。")
        if user == self.leader:
            raise PetError("你已經是最高出價者了。")
        self.pets.check_room(self.guild, user)
        wallet = self.pets.wallet
        bet = wallet.place_bet(self.guild, user, amount, f"寵物拍賣：{self.species.name}")
        if self.bet is not None:
            wallet.settle(self.bet, self.price)
        self.bet, self.leader, self.price = bet, user, amount
        self.history = [*self.history[-4:], (user, amount)]
        self.until = max(self.until, int(now) + self.EXTEND)

    def finish(self, now: int) -> int | None:
        """成交並把寵物交給得標者，回傳得標者。競標期間領養而超過上限時仍然會得到。"""
        if self.bet is None:
            return None
        with self.pets.db:
            self.pets.db.execute("DELETE FROM open_bets WHERE id = ?", (self.bet,))
            self.pets._insert(self.guild, self.leader, self.species, self.species.name[:MAX_NAME], now)
        self.bet = None
        return self.leader

    def refund(self) -> None:
        if self.bet is not None:
            self.pets.wallet.settle(self.bet, self.price)
            self.bet = None


def pick_species(catalog: Catalog) -> Species | None:
    pool = [s for s in catalog.pets.values() if s.weight]
    return rng.choices(pool, [s.weight for s in pool])[0] if pool else None
