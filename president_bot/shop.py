"""商店道具的購買與使用。"""

from .catalog import Catalog, Good
from .wallet import UserError, Wallet

SCHEMA = """
CREATE TABLE IF NOT EXISTS shop_items (
    guild_id INTEGER NOT NULL, user_id INTEGER NOT NULL, item TEXT NOT NULL,
    uses INTEGER NOT NULL CHECK (uses > 0), PRIMARY KEY (guild_id, user_id, item)
);
"""
HEIST = ("heist_chance", "heist_alarm", "heist_loot")  # 搶劫出發前選擇要不要帶
PASSIVE = ("weapon", "bait", *HEIST)  # 不能從 /道具 使用


class ShopError(UserError):
    pass


class Items:
    def __init__(self, wallet: Wallet, catalog: Catalog):
        self.wallet, self.db, self.catalog = wallet, wallet.db, catalog
        self.db.executescript(SCHEMA)

    def owned(self, guild: int, user: int) -> dict[Good, int]:
        """擁有的道具與剩餘次數，不含已經從清單移除的。"""
        rows = self.db.execute("SELECT item, uses FROM shop_items WHERE guild_id = ? AND user_id = ? ORDER BY item", (guild, user))
        return {self.catalog.shop[item]: n for item, n in rows if item in self.catalog.shop}

    def buy(self, guild: int, user: int, good: Good) -> None:
        if good.type in ("role", "license"):
            raise ValueError("身份組與駕照不是道具")
        with self.db:
            self.wallet._change(guild, user, -good.price, f"商店：{good.name}")
            self._give(guild, user, good, good.uses)

    def _give(self, guild: int, user: int, good: Good, uses: int) -> None:
        self.db.execute(
            "INSERT INTO shop_items VALUES (?, ?, ?, ?) ON CONFLICT DO UPDATE SET uses = uses + excluded.uses", (guild, user, good.id, uses)
        )

    def _spend(self, guild: int, user: int, good: Good) -> None:
        where = (guild, user, good.id)
        if self.db.execute("DELETE FROM shop_items WHERE guild_id = ? AND user_id = ? AND item = ? AND uses = 1", where).rowcount:
            return
        if not self.db.execute("UPDATE shop_items SET uses = uses - 1 WHERE guild_id = ? AND user_id = ? AND item = ?", where).rowcount:
            raise ShopError(f"你沒有{good.name}。")

    def spend(self, guild: int, user: int, good: Good) -> None:
        with self.db:
            self._spend(guild, user, good)

    def give_back(self, guild: int, user: int, good: Good) -> None:
        with self.db:
            self._give(guild, user, good, 1)

    def best(self, guild: int, user: int, kind: str) -> Good | None:
        return max((g for g in self.owned(guild, user) if g.type == kind), key=lambda g: g.power, default=None)

    def _spend_best(self, guild: int, user: int, kind: str) -> Good | None:
        """使用一次效果最好的武器或魚餌，必須在交易中呼叫。"""
        best = self.best(guild, user, kind)
        if best:
            self._spend(guild, user, best)
        return best

    def spend_best(self, guild: int, user: int, kind: str) -> Good | None:
        with self.db:
            return self._spend_best(guild, user, kind)
