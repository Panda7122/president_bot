"""房地產的買賣、租賃與居住地。搬家會影響寵物，所以由 Pets 呼叫這裡有底線的方法。"""

from dataclasses import dataclass

from .catalog import Catalog, Property
from .wallet import InsufficientFunds, UserError, Wallet

SCHEMA = """
CREATE TABLE IF NOT EXISTS estates (
    guild_id INTEGER NOT NULL, user_id INTEGER NOT NULL, property TEXT NOT NULL,
    rented INTEGER NOT NULL, paid_until INTEGER NOT NULL, home INTEGER NOT NULL DEFAULT 0, warned INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (guild_id, user_id, property)
);
"""
DAY = 86_400
SELL_PERCENT = 80
WARN_SECONDS = 6 * 3_600  # 扣租前多久檢查餘額


class EstateError(UserError):
    pass


@dataclass(frozen=True)
class Holding:
    place: Property
    rented: bool
    paid_until: int  # 租金付到什麼時候，買的為 0
    home: bool


class Estate:
    def __init__(self, wallet: Wallet, catalog: Catalog):
        self.wallet, self.db, self.catalog = wallet, wallet.db, catalog
        self.db.executescript(SCHEMA)

    def holdings(self, guild: int, user: int) -> dict[str, Holding]:
        """擁有與承租的房子，不含已經從清單移除的。"""
        rows = self.db.execute(
            "SELECT property, rented, paid_until, home FROM estates WHERE guild_id = ? AND user_id = ? ORDER BY rowid", (guild, user)
        )
        places = self.catalog.properties
        return {x: Holding(places[x], bool(rented), until, bool(home)) for x, rented, until, home in rows if x in places}

    def home(self, guild: int, user: int) -> Property | None:
        return next((h.place for h in self.holdings(guild, user).values() if h.home), None)

    def need(self, guild: int, user: int, place: Property) -> Holding:
        held = self.holdings(guild, user).get(place.id)
        if held is None:
            raise EstateError(f"你沒有{place.name}。")
        return held

    # ---------- 以下必須在交易中呼叫 ----------
    def _move(self, guild: int, user: int, place: Property | None) -> None:
        self.db.execute(
            "UPDATE estates SET home = (property = ?) WHERE guild_id = ? AND user_id = ?", (place.id if place else "", guild, user)
        )

    def _buy(self, guild: int, user: int, place: Property) -> None:
        """買下並搬進去。正在租的同一間會直接變成自己的。"""
        if not place.price:
            raise EstateError(f"{place.name}是公共場所，不能買。")
        held = self.holdings(guild, user).get(place.id)
        if held and not held.rented:
            raise EstateError(f"你已經擁有{place.name}了。")
        self.wallet._change(guild, user, -place.price, f"買房：{place.name}")
        self.db.execute("INSERT OR REPLACE INTO estates (guild_id, user_id, property, rented, paid_until) VALUES (?, ?, ?, 0, 0)", (guild, user, place.id))
        self._move(guild, user, place)

    def _rent(self, guild: int, user: int, place: Property, now: int) -> None:
        """先付一天租金並搬進去。"""
        held = self.holdings(guild, user)
        if place.id in held:
            raise EstateError(f"你已經{'住在' if held[place.id].rented else '擁有'}{place.name}了。")
        if other := next((h.place.name for h in held.values() if h.rented), None):
            raise EstateError(f"一次只能租或借住一個地方，請先搬離{other}。")
        if place.rent:
            self.wallet._change(guild, user, -place.rent, f"租金：{place.name}")
        self.db.execute("INSERT INTO estates (guild_id, user_id, property, rented, paid_until) VALUES (?, ?, ?, 1, ?)", (guild, user, place.id, now + DAY))
        self._move(guild, user, place)

    def _leave(self, guild: int, user: int, place: Property) -> int:
        """退租或賣掉，回傳賣得的金額。住在裡面時會搬到自己的其他房子。"""
        held = self.need(guild, user, place)
        money = 0 if held.rented else place.price * SELL_PERCENT // 100
        self.db.execute("DELETE FROM estates WHERE guild_id = ? AND user_id = ? AND property = ?", (guild, user, place.id))
        if money:
            self.wallet._change(guild, user, money, f"賣房：{place.name}")
        if held.home:
            self._move(guild, user, next((h.place for h in self.holdings(guild, user).values()), None))
        return money

    def due(self, now: int) -> list[tuple[int, int, Property]]:
        """租金到期的 (伺服器, 使用者, 房子)。"""
        rows = self.db.execute("SELECT guild_id, user_id, property FROM estates WHERE rented = 1 AND paid_until <= ?", (now,))
        return [(g, u, self.catalog.properties[x]) for g, u, x in rows if x in self.catalog.properties]

    def _charge(self, guild: int, user: int, place: Property, now: int) -> bool:
        """扣下一天的租金，餘額不足時回傳 False。"""
        try:
            if place.rent:
                self.wallet._change(guild, user, -place.rent, f"租金：{place.name}")
        except InsufficientFunds:
            return False
        self.db.execute(
            "UPDATE estates SET paid_until = ?, warned = 0 WHERE guild_id = ? AND user_id = ? AND property = ?", (now + DAY, guild, user, place.id)
        )
        return True

    def _short(self, now: int) -> list[tuple[int, int, Property, int]]:
        """快要扣租但餘額不足的人，每次到期前只列出一次。"""
        found = []
        for guild, user, item, until in self.db.execute(
            "SELECT guild_id, user_id, property, paid_until FROM estates WHERE rented = 1 AND warned = 0 AND paid_until <= ?", (now + WARN_SECONDS,)
        ).fetchall():
            place = self.catalog.properties.get(item)
            if place and self.wallet._balance(guild, user) < place.rent:
                self.db.execute("UPDATE estates SET warned = 1 WHERE guild_id = ? AND user_id = ? AND property = ?", (guild, user, item))
                found.append((guild, user, place, until))
        return found
