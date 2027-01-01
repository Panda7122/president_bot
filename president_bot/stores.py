"""刮刮樂與彩票的資料存取。與錢包共用同一個資料庫，扣款和出票在同一筆交易中完成。"""

import json
from datetime import datetime

from .games import lottery, scratch
from .wallet import TAIPEI, Wallet

SCHEMA = """
CREATE TABLE IF NOT EXISTS scratch_stock (
    guild_id INTEGER NOT NULL, edition TEXT NOT NULL, prize INTEGER NOT NULL,
    remaining INTEGER NOT NULL CHECK (remaining >= 0),
    PRIMARY KEY (guild_id, edition, prize)
);
CREATE TABLE IF NOT EXISTS lottery_tickets (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    guild_id INTEGER NOT NULL, user_id INTEGER NOT NULL, game TEXT NOT NULL, draw_date TEXT NOT NULL,
    numbers TEXT NOT NULL, special INTEGER NOT NULL, tier TEXT, prize INTEGER
);
CREATE INDEX IF NOT EXISTS lottery_pending ON lottery_tickets (prize, draw_date);
CREATE TABLE IF NOT EXISTS lottery_draws (
    guild_id INTEGER NOT NULL, game TEXT NOT NULL, draw_date TEXT NOT NULL,
    numbers TEXT NOT NULL, special INTEGER NOT NULL,
    PRIMARY KEY (guild_id, game, draw_date)
);
CREATE TABLE IF NOT EXISTS lottery_pools (
    guild_id INTEGER NOT NULL, game TEXT NOT NULL, tier TEXT NOT NULL, amount INTEGER NOT NULL,
    PRIMARY KEY (guild_id, game, tier)
);
CREATE TABLE IF NOT EXISTS settings (
    guild_id INTEGER NOT NULL, key TEXT NOT NULL, value TEXT NOT NULL,
    PRIMARY KEY (guild_id, key)
);
"""


class Settings:
    def __init__(self, wallet: Wallet):
        self.db = wallet.db
        self.db.executescript(SCHEMA)

    def get(self, guild: int, key: str) -> str | None:
        row = self.db.execute("SELECT value FROM settings WHERE guild_id = ? AND key = ?", (guild, key)).fetchone()
        return row[0] if row else None

    def set(self, guild: int, key: str, value: str) -> None:
        with self.db:
            self.db.execute("INSERT OR REPLACE INTO settings VALUES (?, ?, ?)", (guild, key, value))


class ScratchStore:
    def __init__(self, wallet: Wallet):
        self.wallet, self.db = wallet, wallet.db
        self.db.executescript(SCHEMA)

    def stock(self, guild: int, edition: scratch.Edition) -> dict[int, int]:
        """各獎金的剩餘張數，0 為沒中。尚未開賣或售完時視為全新一批。"""
        rows = dict(
            self.db.execute(
                "SELECT prize, remaining FROM scratch_stock WHERE guild_id = ? AND edition = ?", (guild, edition.name)
            )
        )
        return rows if sum(rows.values()) else scratch.full_stock(edition)

    def buy(self, guild: int, user: int, edition: scratch.Edition) -> int:
        """購買一張並立即派彩，回傳獎金。"""
        with self.db:
            self.wallet._change(guild, user, -edition.price, f"刮刮樂 {edition.name}：購買")
            stock = self.stock(guild, edition)
            prize = scratch.draw_prize(edition, stock)
            stock[prize] -= 1
            self.db.executemany(
                "INSERT OR REPLACE INTO scratch_stock VALUES (?, ?, ?, ?)",
                [(guild, edition.name, p, n) for p, n in stock.items()],
            )
            if prize:
                self.wallet._change(guild, user, prize, f"刮刮樂 {edition.name}：派彩")
        return prize


class LotteryStore:
    def __init__(self, wallet: Wallet):
        self.wallet, self.db = wallet, wallet.db
        self.db.executescript(SCHEMA)

    def buy(self, guild: int, user: int, game: lottery.Lottery, picks: list[tuple[list[int], int]], now: datetime) -> str:
        """購買多注，回傳開獎日期。"""
        date = lottery.next_draw(game, now)
        with self.db:
            self.wallet._change(guild, user, -game.price * len(picks), f"{game.name}：購買")
            self.db.executemany(
                "INSERT INTO lottery_tickets (guild_id, user_id, game, draw_date, numbers, special) VALUES (?, ?, ?, ?, ?, ?)",
                [(guild, user, game.name, date, json.dumps(n), s) for n, s in picks],
            )
        return date

    def due(self, now: datetime) -> list[tuple[int, str, str]]:
        """已到開獎時間、還沒開獎的 (伺服器, 彩種, 日期)。機器人離線期間錯過的也會補開。"""
        rows = self.db.execute(
            "SELECT DISTINCT guild_id, game, draw_date FROM lottery_tickets WHERE prize IS NULL "
            "AND draw_date <= ? ORDER BY draw_date", (now.astimezone(TAIPEI).date().isoformat(),)
        ).fetchall()
        return [row for row in rows if lottery.draw_moment(row[2]) <= now]

    def pools(self, guild: int, game: str) -> dict[str, int]:
        return dict(self.db.execute("SELECT tier, amount FROM lottery_pools WHERE guild_id = ? AND game = ?", (guild, game)))

    def draw(self, guild: int, name: str, date: str, result: tuple[list[int], int] | None = None):
        """開獎並派彩。回傳 (號碼, 特別號, [(使用者, 獎項, 獎金)])。result 只供測試指定號碼。"""
        game = lottery.LOTTERIES[name]
        numbers, special = result or lottery.draw(game)
        with self.db:
            tickets = self.db.execute(
                "SELECT id, user_id, numbers, special FROM lottery_tickets "
                "WHERE guild_id = ? AND game = ? AND draw_date = ? AND prize IS NULL", (guild, name, date)
            ).fetchall()
            tiers = {t[0]: lottery.tier(game, json.loads(t[2]), t[3], numbers, special) for t in tickets}
            counts: dict[str, int] = {}
            for won in filter(None, tiers.values()):
                counts[won] = counts.get(won, 0) + 1
            each, pools = lottery.prizes(game, counts, len(tickets) * game.price, self.pools(guild, name))
            winners = []
            for ticket_id, user, *_ in tickets:
                won = tiers[ticket_id]
                prize = each.get(won, 0)
                self.db.execute("UPDATE lottery_tickets SET tier = ?, prize = ? WHERE id = ?", (won, prize, ticket_id))
                if won:
                    winners.append((user, won, prize))
                    if prize:
                        self.wallet._change(guild, user, prize, f"{name}：{won}")
            self.db.execute(
                "INSERT INTO lottery_draws VALUES (?, ?, ?, ?, ?)", (guild, name, date, json.dumps(numbers), special)
            )
            self.db.executemany(
                "INSERT OR REPLACE INTO lottery_pools VALUES (?, ?, ?, ?)",
                [(guild, name, t, amount) for t, amount in pools.items()],
            )
        return numbers, special, winners

    def mine(self, guild: int, user: int, limit: int = 15):
        return self.db.execute(
            "SELECT game, draw_date, numbers, special, tier, prize FROM lottery_tickets "
            "WHERE guild_id = ? AND user_id = ? ORDER BY id DESC LIMIT ?", (guild, user, limit)
        ).fetchall()

    def history(self, guild: int, game: str, limit: int = 5):
        return self.db.execute(
            "SELECT draw_date, numbers, special FROM lottery_draws WHERE guild_id = ? AND game = ? "
            "ORDER BY draw_date DESC LIMIT ?", (guild, game, limit)
        ).fetchall()
