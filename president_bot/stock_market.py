"""聊天頻道股票的計價規則與資料存取。股價以「分」為單位的整數儲存。"""

from dataclasses import dataclass
from datetime import date, datetime, timedelta

from .games.casino import rng
from .wallet import TAIPEI, InsufficientFunds, UserError, Wallet, fee_for

UPDATE_MINUTES = 10
OPEN_HOUR = 12  # 中午 12:00 開市，午夜 00:00 收市
SENTIMENT_IMPACT = 0.05
VOICE_IMPACT = 0.001
STREAM_WEIGHT = 2
VOICE_THRESHOLD = 7
NOISE = 0.01
DAILY_LIMIT = 50  # 漲跌停（%）
MIN_PRICE = 100
MESSAGES_PER_USER = 5
FULL_CHATTERS = 5  # 幾個人聊天時，情緒才有完整的影響力；只有 1 人時完全沒有
MAX_ORDERS = 20  # 每人的委託數量
# 股價一期最多變動約 6%，槓桿上限與平倉線要讓大多數情況在虧光保證金之前平倉
MAX_LEVERAGE = 5
LIQUIDATE_PERCENT = 20  # 剩餘價值降到保證金的 20% 就強制平倉
MAX_MARGIN = 100_000  # 每人所有倉位的保證金合計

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
    positive INTEGER NOT NULL, negative INTEGER NOT NULL, neutral INTEGER NOT NULL, chatters INTEGER NOT NULL,
    voice REAL NOT NULL, streams REAL NOT NULL,
    PRIMARY KEY (channel_id, at)
);
-- 定期定額填 amount、every、next_day；到價買賣填 price、above、shares（賣出時 NULL 是全部）、buying
CREATE TABLE IF NOT EXISTS stock_orders (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    guild_id INTEGER NOT NULL, user_id INTEGER NOT NULL, channel_id INTEGER NOT NULL,
    amount INTEGER, every INTEGER, next_day TEXT,
    price INTEGER, above INTEGER, shares INTEGER, buying INTEGER NOT NULL DEFAULT 0
);
-- 槓桿倉位，side 為 1 是做多、-1 是做空
CREATE TABLE IF NOT EXISTS stock_positions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    guild_id INTEGER NOT NULL, user_id INTEGER NOT NULL, channel_id INTEGER NOT NULL,
    side INTEGER NOT NULL CHECK (side IN (1, -1)), margin INTEGER NOT NULL CHECK (margin > 0),
    leverage INTEGER NOT NULL, entry INTEGER NOT NULL
);
"""


class MarketError(UserError):
    pass


def is_open(now: datetime) -> bool:
    return now.astimezone(TAIPEI).hour >= OPEN_HOUR


def trading_day(now: datetime) -> str:
    """所屬的交易日，開市前仍算前一個交易日。"""
    return (now.astimezone(TAIPEI) - timedelta(hours=OPEN_HOUR)).date().isoformat()


def days_later(day: str, days: int) -> str:
    return (date.fromisoformat(day) + timedelta(days=days)).isoformat()


def affordable(price: int, budget: int) -> int:
    """含手續費不超過 budget 元，最多能買幾股。"""
    shares = budget * 100 // price
    while shares and (cost := -(-price * shares // 100)) + fee_for(cost) > budget:
        shares -= max(1, (cost + fee_for(cost) - budget) * 100 // price // 2)
    return max(0, shares)


def sentiment_score(chat: list[list[str]]) -> float:
    """chat 是每個人的訊息分類。先算每個人的平均再平均，多發訊息的人不會更有份量，人越少影響越小。"""
    if len(chat) < 2:
        return 0.0
    moods = [(kinds.count("positive") - kinds.count("negative")) / len(kinds) for kinds in chat]
    return sum(moods) / len(moods) * min(1.0, (len(chat) - 1) / (FULL_CHATTERS - 1))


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
    """收集一期內的訊息。同一人最多 5 則，同一人的重複內容只計一次。只存在記憶體，分析後即丟棄。"""

    def __init__(self):
        self.users: dict[int, list[str]] = {}

    def add(self, user: int, text: str) -> None:
        text = " ".join(text.split())
        if not text:
            return
        texts = self.users.setdefault(user, [])
        if text not in texts and len(texts) < MESSAGES_PER_USER:
            texts.append(text)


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


@dataclass(frozen=True)
class Order:
    """定期定額（amount 有值）或到價買賣（price 有值）。"""

    id: int
    guild_id: int
    user_id: int
    channel_id: int
    amount: int | None
    every: int | None
    next_day: str | None
    price: int | None
    above: int | None
    shares: int | None
    buying: int


@dataclass(frozen=True)
class Position:
    """槓桿倉位。部位大小是保證金乘以槓桿，最多虧光保證金。"""

    id: int
    guild_id: int
    user_id: int
    channel_id: int
    side: int
    margin: int
    leverage: int
    entry: int

    @property
    def title(self) -> str:
        return f"{'📈 做多' if self.side > 0 else '📉 做空'} {self.leverage} 倍"

    def profit(self, price: int) -> int:
        """損益，最多虧掉保證金。不足 1 元的部分捨去。"""
        return max(-self.margin, self.side * self.margin * self.leverage * (price - self.entry) // self.entry)

    def must_close(self, price: int) -> bool:
        return (self.margin + self.profit(price)) * 100 <= self.margin * LIQUIDATE_PERCENT

    @property
    def liquidation_price(self) -> int:
        """大約會被強制平倉的股價。"""
        move = self.entry * (100 - LIQUIDATE_PERCENT) // (100 * self.leverage)
        return self.entry - self.side * move


@dataclass(frozen=True)
class Notice:
    """委託執行的結果，要通知本人。"""

    user_id: int
    channel_id: int
    text: str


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
            for position in self._positions("channel_id = ?", channel):
                self._close(position, stock.price, "股票：下市平倉")
            rows = self.db.execute(
                "SELECT user_id, shares FROM stock_holdings WHERE channel_id = ? AND shares > 0", (channel,)
            ).fetchall()
            for user, shares in rows:
                self.wallet._change(stock.guild_id, user, stock.price * shares // 100, "股票：下市買回")
            for table in ("stock_orders", "stock_holdings", "stock_history", "stocks"):
                self.db.execute(f"DELETE FROM {table} WHERE channel_id = ?", (channel,))
        return len(rows)

    def update(
        self, channel: int, now: datetime, chat: list[list[str]], people: float, streams: float, noise: float | None = None
    ) -> Stock:
        stock = self.get(channel)
        # 以這一期的起點判斷交易日；新的交易日以前一日收盤價為基準
        day = trading_day(now - timedelta(minutes=UPDATE_MINUTES))
        base = stock.base if stock.day == day else stock.price
        voice = voice_score(people, streams) if stock.voice_id else 0.0
        noise = rng.uniform(-NOISE, NOISE) if noise is None else noise
        price = next_price(stock.price, base, sentiment_score(chat), voice, noise)
        totals = [sum(kinds.count(k) for kinds in chat) for k in ("positive", "negative", "neutral")]
        with self.db:
            self.db.execute("UPDATE stocks SET price = ?, base = ?, day = ? WHERE channel_id = ?", (price, base, day, channel))
            self.db.execute(
                "INSERT OR REPLACE INTO stock_history VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (channel, int(now.timestamp()), price, *totals, len(chat), people, streams),
            )
        return self.get(channel)

    def history(self, channel: int, limit: int = 60):
        rows = self.db.execute(
            "SELECT at, price, positive, negative, neutral, chatters, voice, streams FROM stock_history "
            "WHERE channel_id = ? ORDER BY at DESC LIMIT ?", (channel, limit)
        ).fetchall()
        return rows[::-1]

    def buy(self, guild: int, user: int, channel: int, shares: int, now: datetime) -> tuple[int, int]:
        """買進，回傳 (含手續費的花費, 手續費)。手續費也算在成本內。不足 1 元的部分無條件進位。"""
        stock = self._tradable(channel, now)
        with self.db:
            return self._buy(stock, guild, user, shares)

    def _buy(self, stock: Stock, guild: int, user: int, shares: int) -> tuple[int, int]:
        cost = -(-stock.price * shares // 100)
        fee = fee_for(cost)
        cost += fee
        self.wallet._change(guild, user, -cost, "股票：買進")
        self.db.execute(
            "INSERT INTO stock_holdings VALUES (?, ?, ?, ?, ?) ON CONFLICT (user_id, channel_id) "
            "DO UPDATE SET shares = shares + excluded.shares, cost = cost + excluded.cost",
            (guild, user, stock.channel_id, shares, cost),
        )
        return cost, fee

    def sell(self, guild: int, user: int, channel: int, shares: int, now: datetime) -> tuple[int, int]:
        """賣出，回傳 (收入, 損益)。不足 1 元的部分捨去。"""
        stock = self._tradable(channel, now)
        with self.db:
            return self._sell(stock, guild, user, shares)

    def _held(self, user: int, channel: int) -> tuple[int, int]:
        """(股數, 成本)"""
        return self.db.execute(
            "SELECT shares, cost FROM stock_holdings WHERE user_id = ? AND channel_id = ?", (user, channel)
        ).fetchone() or (0, 0)

    def _sell(self, stock: Stock, guild: int, user: int, shares: int) -> tuple[int, int]:
        held, cost = self._held(user, stock.channel_id)
        if shares > held:
            raise MarketError(f"持股不足，目前只有 {held:,} 股。")
        income, part = stock.price * shares // 100, cost * shares // held
        self.db.execute(
            "UPDATE stock_holdings SET shares = shares - ?, cost = cost - ? WHERE user_id = ? AND channel_id = ?",
            (shares, part, user, stock.channel_id),
        )
        if income:
            self.wallet._change(guild, user, income, "股票：賣出")
        return income, income - part

    # ---------- 委託 ----------
    def orders(self, guild: int, user: int) -> list[Order]:
        rows = self.db.execute("SELECT * FROM stock_orders WHERE guild_id = ? AND user_id = ? ORDER BY id", (guild, user))
        return [Order(*row) for row in rows]

    def _check_room(self, guild: int, user: int) -> None:
        if len(self.orders(guild, user)) >= MAX_ORDERS:
            raise MarketError(f"每人最多 {MAX_ORDERS} 筆委託，請先取消不需要的。")

    def add_plan(self, guild: int, user: int, channel: int, amount: int, every: int, now: datetime) -> str:
        """定期定額，同一檔股票只保留一筆，重複設定會取代。回傳第一次買進的日期。"""
        self.get(channel)
        first = days_later(trading_day(now), 1)
        with self.db:
            self.db.execute(
                "DELETE FROM stock_orders WHERE guild_id = ? AND user_id = ? AND channel_id = ? AND amount IS NOT NULL",
                (guild, user, channel),
            )
            self._check_room(guild, user)
            self.db.execute(
                "INSERT INTO stock_orders (guild_id, user_id, channel_id, amount, every, next_day) VALUES (?, ?, ?, ?, ?, ?)",
                (guild, user, channel, amount, every, first),
            )
        return first

    def add_target(self, guild: int, user: int, channel: int, price: int, shares: int | None, buying: bool = False) -> bool:
        """到價買進或賣出。目標高於現價（等它漲到）回傳 True，低於現價（等它跌到）回傳 False。"""
        stock = self.get(channel)
        held = self._held(user, channel)[0]
        if not buying and (not held or (shares or 0) > held):
            raise MarketError(f"持股不足，目前只有 {held:,} 股。")
        if price == stock.price:
            raise MarketError(f"目標價和目前股價相同（{money(price)} 元），請直接買賣。")
        self._check_room(guild, user)
        above = price > stock.price
        with self.db:
            self.db.execute(
                "INSERT INTO stock_orders (guild_id, user_id, channel_id, price, above, shares, buying) VALUES (?, ?, ?, ?, ?, ?, ?)",
                (guild, user, channel, price, above, shares, buying),
            )
        return above

    def cancel(self, guild: int, user: int, order: int) -> None:
        with self.db:
            if not self.db.execute(
                "DELETE FROM stock_orders WHERE id = ? AND guild_id = ? AND user_id = ?", (order, guild, user)
            ).rowcount:
                raise MarketError("沒有這筆委託，請先用 `/股票 委託` 查看編號。")

    def run_plans(self, now: datetime) -> list[Notice]:
        """執行到期的定期定額。機器人離線錯過的日子不會補買。"""
        if not is_open(now):
            return []
        today, notices = trading_day(now), []
        rows = self.db.execute("SELECT * FROM stock_orders WHERE next_day <= ? ORDER BY id", (today,)).fetchall()
        for order in map(lambda row: Order(*row), rows):
            stock = self.get(order.channel_id)
            shares = affordable(stock.price, order.amount)
            with self.db:  # 買進和下次日期一起寫入，不會重複買
                self.db.execute("UPDATE stock_orders SET next_day = ? WHERE id = ?", (days_later(today, order.every), order.id))
                if not shares:
                    text = f"📅 定期定額略過：{order.amount:,} 元不夠買 1 股（股價 {money(stock.price)} 元）"
                else:
                    try:
                        cost, fee = self._buy(stock, order.guild_id, order.user_id, shares)
                        text = f"📅 定期定額買進 **{shares:,}** 股，股價 {money(stock.price)} 元，花費 **{cost:,}** 元（含手續費 {fee:,} 元）"
                    except InsufficientFunds:
                        text = "📅 定期定額略過：餘額不足，下次會再試"
            notices.append(Notice(order.user_id, order.channel_id, text))
        return notices

    def run_targets(self, channel: int) -> list[Notice]:
        """股價更新後，執行已經到價的買賣委託，以目前股價成交。"""
        stock, notices = self.get(channel), []
        rows = self.db.execute(
            "SELECT * FROM stock_orders WHERE channel_id = ? AND price IS NOT NULL "
            "AND CASE WHEN above THEN ? >= price ELSE ? <= price END ORDER BY id", (channel, stock.price, stock.price)
        ).fetchall()
        for order in map(lambda row: Order(*row), rows):
            title = "🎯 停利" if order.above else "🛑 停損"
            with self.db:
                self.db.execute("DELETE FROM stock_orders WHERE id = ?", (order.id,))
                if order.buying:
                    notices.append(Notice(order.user_id, channel, self._buy_target(stock, order)))
                    continue
                held = self._held(order.user_id, channel)[0]
                shares = min(held, order.shares or held)
                if shares:
                    income, profit = self._sell(stock, order.guild_id, order.user_id, shares)
                    text = f"{title}賣出 **{shares:,}** 股，股價 {money(stock.price)} 元，收入 **{income:,}** 元（損益 {profit:+,}）"
                else:
                    text = f"{title}到價，但已經沒有持股，委託取消"
            notices.append(Notice(order.user_id, channel, text))
        return notices

    def _buy_target(self, stock: Stock, order: Order) -> str:
        try:
            cost, fee = self._buy(stock, order.guild_id, order.user_id, order.shares)
        except InsufficientFunds:
            return f"🛒 到價買進失敗：股價已到 {money(stock.price)} 元，但餘額不足，委託取消"
        return f"🛒 到價買進 **{order.shares:,}** 股，股價 {money(stock.price)} 元，花費 **{cost:,}** 元（含手續費 {fee:,} 元）"

    # ---------- 槓桿 ----------
    def _positions(self, where: str, *args) -> list[Position]:
        return [Position(*row) for row in self.db.execute(f"SELECT * FROM stock_positions WHERE {where} ORDER BY id", args)]

    def positions(self, guild: int, user: int) -> list[Position]:
        return self._positions("guild_id = ? AND user_id = ?", guild, user)

    def open_position(
        self, guild: int, user: int, channel: int, side: int, margin: int, leverage: int, now: datetime
    ) -> tuple[Position, int]:
        """開倉，回傳 (倉位, 手續費)。手續費依保證金計算，另外收取。"""
        if margin <= 0 or not 1 <= leverage <= MAX_LEVERAGE:
            raise ValueError("保證金或槓桿超出範圍")
        stock = self._tradable(channel, now)
        room = MAX_MARGIN - sum(p.margin for p in self.positions(guild, user))
        if margin > room:
            raise MarketError(f"每人保證金合計最多 {MAX_MARGIN:,} 元，你還能投入 {room:,} 元。")
        fee = fee_for(margin)
        with self.db:
            self.wallet._change(guild, user, -margin - fee, "股票：開倉")
            number = self.db.execute(
                "INSERT INTO stock_positions (guild_id, user_id, channel_id, side, margin, leverage, entry) VALUES (?, ?, ?, ?, ?, ?, ?)",
                (guild, user, channel, side, margin, leverage, stock.price),
            ).lastrowid
        return Position(number, guild, user, channel, side, margin, leverage, stock.price), fee

    def close_position(self, guild: int, user: int, number: int, now: datetime) -> tuple[Position, int, int]:
        """平倉，回傳 (倉位, 拿回的金額, 損益)。"""
        found = self._positions("id = ? AND guild_id = ? AND user_id = ?", number, guild, user)
        if not found:
            raise MarketError("沒有這個倉位，請先用 `/股票 倉位` 查看編號。")
        stock = self._tradable(found[0].channel_id, now)
        with self.db:
            return found[0], *self._close(found[0], stock.price, "股票：平倉")

    def _close(self, position: Position, price: int, reason: str) -> tuple[int, int]:
        profit = position.profit(price)
        self.db.execute("DELETE FROM stock_positions WHERE id = ?", (position.id,))
        if position.margin + profit:
            self.wallet._change(position.guild_id, position.user_id, position.margin + profit, reason)
        return position.margin + profit, profit

    def run_liquidations(self, channel: int) -> list[Notice]:
        """股價更新後，強制平倉剩餘價值太低的倉位。"""
        stock, notices = self.get(channel), []
        for position in self._positions("channel_id = ?", channel):
            if position.must_close(stock.price):
                with self.db:
                    back, profit = self._close(position, stock.price, "股票：強制平倉")
                notices.append(Notice(
                    position.user_id, channel,
                    f"💥 強制平倉：{position.title}，股價 {money(position.entry)} → {money(stock.price)} 元，"
                    f"拿回 **{back:,}** 元（損益 {profit:+,}）",
                ))
        return notices

    def _tradable(self, channel: int, now: datetime) -> Stock:
        if not is_open(now):
            raise MarketError("現在休市，交易時間為每天 12:00 到 24:00。")
        return self.get(channel)

    def holdings(self, guild: int, user: int):
        return self.db.execute(
            "SELECT h.channel_id, h.shares, h.cost, s.price FROM stock_holdings h JOIN stocks s USING (channel_id) "
            "WHERE h.guild_id = ? AND h.user_id = ? AND h.shares > 0", (guild, user)
        ).fetchall()
