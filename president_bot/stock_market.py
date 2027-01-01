"""聊天頻道股票的計價規則與資料存取。股價以「分」為單位的整數儲存。"""

from dataclasses import dataclass
from datetime import datetime, timedelta

from .games.casino import rng
from .wallet import TAIPEI, Wallet

UPDATE_MINUTES = 10
SENTIMENT_IMPACT = 0.05
VOICE_IMPACT = 0.001
STREAM_WEIGHT = 2
VOICE_THRESHOLD = 7
NOISE = 0.01
DAILY_LIMIT = 50  # 漲跌停（%）
MIN_PRICE = 100
MESSAGES_PER_USER = 5

SCHEMA = """
CREATE TABLE IF NOT EXISTS stocks (
    channel_id INTEGER PRIMARY KEY, guild_id INTEGER NOT NULL, voice_id INTEGER,
    price INTEGER NOT NULL CHECK (price > 0), base INTEGER NOT NULL, day TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS stock_holdings (
    guild_id INTEGER NOT NULL, user_id INTEGER NOT NULL, channel_id INTEGER NOT NULL,
    shares INTEGER NOT NULL CHECK (shares >= 0), cost INTEGER NOT NULL,
    PRIMARY KEY (user_id, channel_id)
);
CREATE TABLE IF NOT EXISTS stock_history (
    channel_id INTEGER NOT NULL, at INTEGER NOT NULL, price INTEGER NOT NULL,
    positive INTEGER NOT NULL, negative INTEGER NOT NULL, neutral INTEGER NOT NULL,
    voice REAL NOT NULL, streams REAL NOT NULL,
    PRIMARY KEY (channel_id, at)
);
"""


class MarketError(Exception):
    """可以直接顯示給使用者的錯誤。"""


def is_open(now: datetime) -> bool:
    """09:00 開市，隔日 05:00 收市。"""
    return not 5 <= now.astimezone(TAIPEI).hour < 9


def trading_day(now: datetime) -> str:
    return (now.astimezone(TAIPEI) - timedelta(hours=9)).date().isoformat()


def sentiment_score(positive: int, negative: int, neutral: int) -> float:
    total = positive + negative + neutral
    return (positive - negative) / total if total else 0.0


def voice_score(people: float, streams: float) -> float:
    if people < VOICE_THRESHOLD:
        return (people - VOICE_THRESHOLD) / VOICE_THRESHOLD
    return min(1.0, (people - VOICE_THRESHOLD + streams * STREAM_WEIGHT) / VOICE_THRESHOLD)


def next_price(price: int, base: int, sentiment: float, voice: float, noise: float) -> int:
    change = sentiment * SENTIMENT_IMPACT + voice * VOICE_IMPACT + noise
    low, high = (base * (100 - DAILY_LIMIT) + 99) // 100, base * (100 + DAILY_LIMIT) // 100
    return max(MIN_PRICE, min(high, max(low, round(price * (1 + change)))))


def money(cents: int) -> str:
    return f"{cents / 100:,.2f}"


class MessageBox:
    """收集一期內的訊息。同一人最多 5 則，重複內容只計一次。只存在記憶體，分析後即丟棄。"""

    def __init__(self):
        self.texts: dict[str, None] = {}
        self.users: dict[int, int] = {}

    def add(self, user: int, text: str) -> None:
        text = " ".join(text.split())
        if text and text not in self.texts and self.users.get(user, 0) < MESSAGES_PER_USER:
            self.texts[text] = None
            self.users[user] = self.users.get(user, 0) + 1


@dataclass(frozen=True)
class Stock:
    channel_id: int
    guild_id: int
    voice_id: int | None
    price: int
    base: int
    day: str

    @property
    def change(self) -> float:
        return self.price / self.base - 1


class StockMarket:
    def __init__(self, wallet: Wallet):
        self.wallet, self.db = wallet, wallet.db
        self.db.executescript(SCHEMA)

    def all(self, guild: int | None = None) -> list[Stock]:
        sql = "SELECT channel_id, guild_id, voice_id, price, base, day FROM stocks"
        args = ()
        if guild is not None:
            sql, args = sql + " WHERE guild_id = ?", (guild,)
        return [Stock(*row) for row in self.db.execute(sql + " ORDER BY price DESC", args)]

    def get(self, channel: int) -> Stock:
        row = self.db.execute(
            "SELECT channel_id, guild_id, voice_id, price, base, day FROM stocks WHERE channel_id = ?", (channel,)
        ).fetchone()
        if row is None:
            raise MarketError("這個頻道沒有上市。")
        return Stock(*row)

    def list_stock(self, guild: int, channel: int, voice: int | None, price: int, now: datetime) -> bool:
        """上市，或更新已上市股票的語音頻道。新上市回傳 True。"""
        with self.db:
            if self.db.execute("UPDATE stocks SET voice_id = ? WHERE channel_id = ?", (voice, channel)).rowcount:
                return False
            self.db.execute("INSERT INTO stocks VALUES (?, ?, ?, ?, ?, ?)", (channel, guild, voice, price, price, trading_day(now)))
        return True

    def delist(self, channel: int) -> int:
        """下市，以目前股價買回所有持股，回傳股東人數。"""
        stock = self.get(channel)
        with self.db:
            rows = self.db.execute(
                "SELECT user_id, shares FROM stock_holdings WHERE channel_id = ? AND shares > 0", (channel,)
            ).fetchall()
            for user, shares in rows:
                self.wallet._change(stock.guild_id, user, stock.price * shares // 100, "股票：下市買回")
            for table in ("stock_holdings", "stock_history", "stocks"):
                self.db.execute(f"DELETE FROM {table} WHERE channel_id = ?", (channel,))
        return len(rows)

    def update(
        self, channel: int, now: datetime, counts: dict[str, int], people: float, streams: float, noise: float | None = None
    ) -> Stock:
        stock = self.get(channel)
        # 以這一期的起點判斷交易日；新的交易日以前一日收盤價為基準
        day = trading_day(now - timedelta(minutes=UPDATE_MINUTES))
        base = stock.base if stock.day == day else stock.price
        voice = voice_score(people, streams) if stock.voice_id else 0.0
        noise = rng.uniform(-NOISE, NOISE) if noise is None else noise
        price = next_price(stock.price, base, sentiment_score(**counts), voice, noise)
        with self.db:
            self.db.execute("UPDATE stocks SET price = ?, base = ?, day = ? WHERE channel_id = ?", (price, base, day, channel))
            self.db.execute(
                "INSERT OR REPLACE INTO stock_history VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (channel, int(now.timestamp()), price, counts["positive"], counts["negative"], counts["neutral"], people, streams),
            )
        return self.get(channel)

    def history(self, channel: int, limit: int = 60):
        rows = self.db.execute(
            "SELECT at, price, positive, negative, neutral, voice, streams FROM stock_history "
            "WHERE channel_id = ? ORDER BY at DESC LIMIT ?", (channel, limit)
        ).fetchall()
        return rows[::-1]

    def buy(self, guild: int, user: int, channel: int, shares: int, now: datetime) -> int:
        """買進，回傳花費。不足 1 元的部分無條件進位。"""
        stock = self._tradable(channel, now)
        cost = -(-stock.price * shares // 100)
        with self.db:
            self.wallet._change(guild, user, -cost, "股票：買進")
            self.db.execute(
                "INSERT INTO stock_holdings VALUES (?, ?, ?, ?, ?) ON CONFLICT (user_id, channel_id) "
                "DO UPDATE SET shares = shares + excluded.shares, cost = cost + excluded.cost",
                (guild, user, channel, shares, cost),
            )
        return cost

    def sell(self, guild: int, user: int, channel: int, shares: int, now: datetime) -> tuple[int, int]:
        """賣出，回傳 (收入, 損益)。不足 1 元的部分捨去。"""
        stock = self._tradable(channel, now)
        row = self.db.execute(
            "SELECT shares, cost FROM stock_holdings WHERE user_id = ? AND channel_id = ?", (user, channel)
        ).fetchone()
        held, cost = row or (0, 0)
        if shares > held:
            raise MarketError(f"持股不足，目前只有 {held:,} 股。")
        income, part = stock.price * shares // 100, cost * shares // held
        with self.db:
            self.db.execute(
                "UPDATE stock_holdings SET shares = shares - ?, cost = cost - ? WHERE user_id = ? AND channel_id = ?",
                (shares, part, user, channel),
            )
            if income:
                self.wallet._change(guild, user, income, "股票：賣出")
        return income, income - part

    def _tradable(self, channel: int, now: datetime) -> Stock:
        if not is_open(now):
            raise MarketError("現在休市，交易時間為 09:00 到隔日 05:00。")
        return self.get(channel)

    def holdings(self, guild: int, user: int):
        return self.db.execute(
            "SELECT h.channel_id, h.shares, h.cost, s.price FROM stock_holdings h JOIN stocks s USING (channel_id) "
            "WHERE h.guild_id = ? AND h.user_id = ? AND h.shares > 0", (guild, user)
        ).fetchall()
