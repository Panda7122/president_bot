"""寵物的狀態與照顧規則。飽食度和心情依經過的時間計算，不需要背景工作。"""

from dataclasses import dataclass

from .catalog import Catalog, Food, Species, Stage
from .wallet import UserError, Wallet

SCHEMA = """
CREATE TABLE IF NOT EXISTS pets (
    guild_id INTEGER NOT NULL, user_id INTEGER NOT NULL, species TEXT NOT NULL, name TEXT NOT NULL,
    exp INTEGER NOT NULL DEFAULT 0, satiety REAL NOT NULL, mood REAL NOT NULL,
    updated INTEGER NOT NULL, played INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (guild_id, user_id)
);
"""
HUNGER_PER_HOUR, BORED_PER_HOUR = 4, 3
HEALTHY = 30  # 飽食度與心情都達到這個數字才會成長
FULL = 95
PLAY_MOOD, PLAY_EXP, PLAY_SATIETY, PLAY_COOLDOWN = 25, 10, 5, 1_800
MAX_NAME = 12


class PetError(UserError):
    pass


def level_exp(level: int) -> int:
    """升到 level 級所需的累計經驗。"""
    return 20 * level * (level - 1)


@dataclass(frozen=True)
class Pet:
    species: Species
    name: str
    exp: int
    satiety: float
    mood: float
    played: int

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
        return self.satiety >= HEALTHY and self.mood >= HEALTHY


def clean_name(text: str) -> str:
    name = " ".join(text.split())
    if not 1 <= len(name) <= MAX_NAME:
        raise PetError(f"名字必須是 1 到 {MAX_NAME} 個字。")
    return name


class Pets:
    def __init__(self, wallet: Wallet, catalog: Catalog):
        self.wallet, self.db, self.catalog = wallet, wallet.db, catalog
        self.db.executescript(SCHEMA)

    def find(self, text: str) -> Species:
        text = text.strip()
        species = self.catalog.pets.get(text) or next((p for p in self.catalog.pets.values() if p.name == text), None)
        if species is None:
            raise PetError("沒有這種寵物，請從選單中選擇。")
        return species

    def get(self, guild: int, user: int, now: int) -> Pet | None:
        row = self.db.execute(
            "SELECT species, name, exp, satiety, mood, updated, played FROM pets WHERE guild_id = ? AND user_id = ?", (guild, user)
        ).fetchone()
        if row is None:
            return None
        species, name, exp, satiety, mood, updated, played = row
        if species not in self.catalog.pets:
            raise PetError(f"寵物清單裡找不到「{species}」，請管理員把牠加回 catalog.toml。")
        hours = max(0, now - updated) / 3600
        return Pet(
            self.catalog.pets[species], name, exp, max(0.0, satiety - hours * HUNGER_PER_HOUR), max(0.0, mood - hours * BORED_PER_HOUR), played
        )

    def need(self, guild: int, user: int, now: int) -> Pet:
        pet = self.get(guild, user, now)
        if pet is None:
            raise PetError("你還沒有寵物，用 `/寵物 領養` 領養一隻吧。")
        return pet

    def adopt(self, guild: int, user: int, species: Species, name: str, now: int) -> None:
        name = clean_name(name)
        if self.db.execute("SELECT 1 FROM pets WHERE guild_id = ? AND user_id = ?", (guild, user)).fetchone():
            raise PetError("一次只能養一隻寵物。")
        with self.db:
            self.wallet._change(guild, user, -species.price, f"領養{species.name}")
            self.db.execute("INSERT INTO pets VALUES (?, ?, ?, ?, 0, 70, 70, ?, 0)", (guild, user, species.id, name, now))

    def _save(self, guild: int, user: int, pet: Pet, satiety: float, mood: float, exp: int, played: int, now: int) -> int:
        """儲存照顧後的狀態，回傳獲得的經驗。照顧前的狀態太差時不會成長。"""
        gained = exp if pet.healthy else 0
        self.db.execute(
            "UPDATE pets SET satiety = ?, mood = ?, exp = exp + ?, updated = ?, played = ? WHERE guild_id = ? AND user_id = ?",
            (min(100, satiety), min(100, mood), gained, now, played, guild, user),
        )
        return gained

    def feed(self, guild: int, user: int, food: Food, now: int) -> int:
        pet = self.need(guild, user, now)
        if pet.satiety >= FULL:
            raise PetError(f"{pet.name}已經很飽，吃不下了。")
        gained = min(100 - pet.satiety, food.satiety)
        with self.db:
            self.wallet._change(guild, user, -food.price, f"寵物：{food.name}")
            return self._save(guild, user, pet, pet.satiety + food.satiety, pet.mood + food.mood, round(gained / 4), pet.played, now)

    def play(self, guild: int, user: int, now: int) -> int:
        pet = self.need(guild, user, now)
        if now < pet.played + PLAY_COOLDOWN:
            raise PetError(f"{pet.name}玩累了，<t:{pet.played + PLAY_COOLDOWN}:R> 再陪牠玩。")
        if pet.satiety < PLAY_SATIETY:
            raise PetError(f"{pet.name}餓到沒力氣玩，先餵牠吃東西吧。")
        with self.db:
            return self._save(guild, user, pet, pet.satiety - PLAY_SATIETY, pet.mood + PLAY_MOOD, PLAY_EXP, now, now)

    def rename(self, guild: int, user: int, name: str) -> str:
        name = clean_name(name)
        with self.db:
            self.db.execute("UPDATE pets SET name = ? WHERE guild_id = ? AND user_id = ?", (name, guild, user))
        return name

    def release(self, guild: int, user: int, name: str) -> None:
        """放生，必須輸入正確的名字以免誤按。"""
        row = self.db.execute("SELECT name FROM pets WHERE guild_id = ? AND user_id = ?", (guild, user)).fetchone()
        if row is None:
            raise PetError("你還沒有寵物。")
        if " ".join(name.split()) != row[0]:
            raise PetError(f"名字不對，請輸入「{row[0]}」確認放生。")
        with self.db:
            self.db.execute("DELETE FROM pets WHERE guild_id = ? AND user_id = ?", (guild, user))
