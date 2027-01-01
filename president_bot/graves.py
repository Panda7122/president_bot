"""寵物靈骨塔。"""

from dataclasses import dataclass
from datetime import datetime

from .catalog import Catalog, Niche, Species
from .wallet import TAIPEI, UserError, Wallet

SCHEMA = """
CREATE TABLE IF NOT EXISTS graves (
    id INTEGER PRIMARY KEY AUTOINCREMENT, guild_id INTEGER NOT NULL, user_id INTEGER NOT NULL,
    species TEXT NOT NULL, name TEXT NOT NULL, level INTEGER NOT NULL, cause TEXT NOT NULL,
    arrived INTEGER NOT NULL, died INTEGER NOT NULL, niche TEXT NOT NULL DEFAULT '', words TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS incense (
    grave_id INTEGER NOT NULL, user_id INTEGER NOT NULL, day TEXT NOT NULL, PRIMARY KEY (grave_id, user_id, day)
);
"""
SHOWN = 25
MAX_WORDS = 60


class GraveError(UserError):
    pass


@dataclass(frozen=True)
class Grave:
    id: int
    user: int
    species: Species
    name: str
    level: int
    cause: str
    arrived: int
    died: int
    niche: Niche | None  # None 是暫時安置區
    words: str
    incense: int


class Graves:
    def __init__(self, wallet: Wallet, catalog: Catalog):
        self.wallet, self.db, self.catalog = wallet, wallet.db, catalog
        self.db.executescript(SCHEMA)

    def _bury(self, guild: int, user: int, species: str, name: str, level: int, cause: str, arrived: int, now: int) -> None:
        """必須在交易中呼叫。"""
        self.db.execute(
            "INSERT INTO graves (guild_id, user_id, species, name, level, cause, arrived, died) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (guild, user, species, name, level, cause, arrived, now),
        )

    def _load(self, where: str, *values) -> list[Grave]:
        rows = self.db.execute(
            "SELECT id, user_id, species, name, level, cause, arrived, died, niche, words, "
            f"(SELECT COUNT(*) FROM incense WHERE grave_id = graves.id) FROM graves WHERE {where} ORDER BY id DESC LIMIT {SHOWN}", values
        )
        return [Grave(*r[:2], self.catalog.pets[r[2]], *r[3:8], self.catalog.niches.get(r[8]), *r[9:]) for r in rows if r[2] in self.catalog.pets]

    def list(self, guild: int, user: int | None = None) -> list[Grave]:
        """最近過世的寵物，user 為 None 時列出整個伺服器的。"""
        return self._load("guild_id = ?", guild) if user is None else self._load("guild_id = ? AND user_id = ?", guild, user)

    def get(self, guild: int, grave_id: int) -> Grave:
        found = self._load("guild_id = ? AND id = ?", guild, grave_id)
        if not found:
            raise GraveError("找不到這個塔位。")
        return found[0]

    def own(self, guild: int, user: int, grave_id: int) -> Grave:
        grave = self.get(guild, grave_id)
        if grave.user != user:
            raise GraveError("只有飼主可以這麼做。")
        return grave

    def place(self, guild: int, user: int, grave_id: int, niche: Niche) -> None:
        grave = self.own(guild, user, grave_id)
        if grave.niche == niche:
            raise GraveError(f"{grave.name}已經在{niche.name}了。")
        with self.db:
            if niche.price:
                self.wallet._change(guild, user, -niche.price, f"靈骨塔：{niche.name}")
            self.db.execute("UPDATE graves SET niche = ? WHERE id = ?", (niche.id, grave_id))

    def write(self, guild: int, user: int, grave_id: int, words: str) -> None:
        self.own(guild, user, grave_id)
        with self.db:
            self.db.execute("UPDATE graves SET words = ? WHERE id = ?", (" ".join(words.split())[:MAX_WORDS], grave_id))

    def burn(self, guild: int, user: int, grave_id: int, now: float) -> None:
        """上香，每人每天對同一隻寵物一次。"""
        grave, day = self.get(guild, grave_id), datetime.fromtimestamp(now, TAIPEI).date().isoformat()
        with self.db:
            if not self.db.execute("INSERT OR IGNORE INTO incense VALUES (?, ?, ?)", (grave_id, user, day)).rowcount:
                raise GraveError(f"你今天已經幫{grave.name}上過香了。")
