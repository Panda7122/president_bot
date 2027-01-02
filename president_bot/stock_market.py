"""股票的計價規則與資料存取。股價以「分」為單位的整數儲存，各類的參數來自 content/stocks.toml。"""

import json
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta

from .games.casino import rng
from .stock_list import EDGES, StockEntry
from .wallet import TAIPEI, GameResult, InsufficientFunds, UserError, Wallet, fee_for

UPDATE_MINUTES = 10
OPEN_HOUR = 12  # 中午 12:00 開市，午夜 00:00 收市
STREAM_WEIGHT = 2
DAILY_LIMIT = 50  # 漲跌停（%）
MIN_PRICE = 100
MESSAGES_PER_USER = 5
MAX_ORDERS = 20  # 每人的委託數量
# 股價一期最多變動約 6%，槓桿上限與平倉線要讓大多數情況在虧光保證金之前平倉
MAX_LEVERAGE = 5
LIQUIDATE_PERCENT = 20  # 剩餘價值降到保證金的 20% 就強制平倉
MAX_MARGIN = 100_000  # 每人所有倉位的保證金合計

SCHEMA = """
CREATE TABLE IF NOT EXISTS stocks (
    stock_id TEXT PRIMARY KEY, guild_id INTEGER NOT NULL, title TEXT NOT NULL,
    price INTEGER NOT NULL CHECK (price > 0), base INTEGER NOT NULL, day TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS stock_holdings (
    guild_id INTEGER NOT NULL, user_id INTEGER NOT NULL, stock_id TEXT NOT NULL,
    shares INTEGER NOT NULL CHECK (shares >= 0), cost INTEGER NOT NULL,
    PRIMARY KEY (user_id, stock_id)
);
CREATE TABLE IF NOT EXISTS stock_history (
    stock_id TEXT NOT NULL, at INTEGER NOT NULL, price INTEGER NOT NULL,
    details TEXT NOT NULL,
    PRIMARY KEY (stock_id, at)
);
-- 定期定額填 amount、every、next_day；到價買賣填 price、above、shares（賣出時 NULL 是全部）、buying
CREATE TABLE IF NOT EXISTS stock_orders (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    guild_id INTEGER NOT NULL, user_id INTEGER NOT NULL, stock_id TEXT NOT NULL,
    amount INTEGER, every INTEGER, next_day TEXT,
    price INTEGER, above INTEGER, shares INTEGER, buying INTEGER NOT NULL DEFAULT 0
);
-- 槓桿倉位，side 為 1 是做多、-1 是做空
CREATE TABLE IF NOT EXISTS stock_positions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    guild_id INTEGER NOT NULL, user_id INTEGER NOT NULL, stock_id TEXT NOT NULL,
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


def sentiment_score(chat: list[list[str]], full: int) -> float:
    """chat 是每個人的訊息分類。先算每個人的平均再平均，多發訊息的人不會更有份量。滿 full 人才有完整的影響。"""
    if len(chat) < 2:
        return 0.0
    moods = [(kinds.count("positive") - kinds.count("negative")) / len(kinds) for kinds in chat]
    return sum(moods) / len(moods) * min(1.0, (len(chat) - 1) / (full - 1))


def crowd_score(people: float, need: int, extra: float = 0) -> float:
    """人數不到 need 時為負，超過時為正，範圍 -1 到 1。extra 只在人數足夠時加分。"""
    if people < need:
        return (people - need) / need
    return min(1.0, (people - need + extra) / need)


def next_price(price: int, base: int, change: float) -> int:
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


@dataclass
class ChatReport:
    """聊天股一期的資料。chat 是每個人的訊息分類。"""

    chat: list[list[str]]
    people: float = 0.0
    streams: float = 0.0

    def change(self, entry: StockEntry) -> float:
        """漲跌幅（%），不含隨機波動。"""
        rules = entry.rules
        voice = crowd_score(self.people, rules["voice_people"], self.streams * STREAM_WEIGHT) if entry.voice else 0.0
        return sentiment_score(self.chat, rules["chatters"]) * rules["sentiment"] + voice * rules["voice_impact"]

    def details(self) -> dict:
        kinds = {k: sum(x.count(k) for x in self.chat) for k in ("positive", "negative", "neutral")}
        return {**kinds, "chatters": len(self.chat), "voice": self.people, "streams": self.streams}


@dataclass
class CasinoReport:
    """賭場股一期的資料，在遊戲結算時累計。"""

    players: set[int] = field(default_factory=set)
    bets: int = 0
    stake: int = 0
    profit: int = 0  # 所有玩家合計賺多少
    expected: float = 0.0  # 依莊家優勢，平均會輸多少

    def add(self, result: GameResult) -> None:
        if result.payout == result.stake:
            return  # 取消的賭局會原額退款，不算有人玩
        self.players.add(result.user)
        self.bets += 1
        self.stake += result.stake
        self.profit += result.payout - result.stake
        self.expected += result.stake * EDGES.get(result.game, 0) / 100

    def change(self, entry: StockEntry) -> float:
        rules = entry.rules
        won = max(-1.0, min(1.0, (self.profit + self.expected) / rules["full_profit"]))
        return won * rules["profit"] + crowd_score(len(self.players), rules["players"]) * rules["activity"]

    def details(self) -> dict:
        return {"players": len(self.players), "bets": self.bets, "stake": self.stake, "profit": self.profit, "expected": round(self.expected)}


@dataclass(frozen=True)
class Stock:
    stock_id: str
    guild_id: int
    title: str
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
    stock_id: str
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
    stock_id: str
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
    stock_id: str
    text: str


class StockMarket:
    def __init__(self, wallet: Wallet):
        self.wallet, self.db = wallet, wallet.db
        self.db.executescript(SCHEMA)
        self.live: dict[str, StockEntry] = {}  # 目前可以交易的股票

    def all(self, guild: int | None = None) -> list[Stock]:
        sql = "SELECT stock_id, guild_id, title, price, base, day FROM stocks"
        args = ()
        if guild is not None:
            sql, args = sql + " WHERE guild_id = ?", (guild,)
        return [Stock(*row) for row in self.db.execute(sql + " ORDER BY price DESC", args)]

    def get(self, stock_id: str) -> Stock:
        row = self.db.execute(
            "SELECT stock_id, guild_id, title, price, base, day FROM stocks WHERE stock_id = ?", (stock_id,)
        ).fetchone()
        if row is None:
            raise MarketError("沒有這檔股票，請從選單選擇。")
        return Stock(*row)

    def list_stock(self, entry: StockEntry, guild: int, now: datetime) -> bool:
        """讓股票可以交易。第一次上市時建立股價並回傳 True，之後只更新名稱。"""
        with self.db:
            row = self.db.execute("SELECT guild_id FROM stocks WHERE stock_id = ?", (entry.id,)).fetchone()
            if row and row[0] != guild:
                raise MarketError(f"{entry.title}已經在其他伺服器上市。")
            if row:
                self.db.execute("UPDATE stocks SET title = ? WHERE stock_id = ?", (entry.title, entry.id))
            else:
                price = entry.price * 100
                self.db.execute("INSERT INTO stocks VALUES (?, ?, ?, ?, ?, ?)", (entry.id, guild, entry.title, price, price, trading_day(now)))
        self.live[entry.id] = entry
        return row is None

    def title(self, stock_id: str) -> str:
        return self.get(stock_id).title

    def find(self, guild: int, text: str) -> Stock:
        """用代號或名稱找股票。"""
        text = text.strip()
        for stock in self.all(guild):
            entry = self.live.get(stock.stock_id)
            if text in (stock.stock_id, stock.title, entry and entry.name):
                return stock
        raise MarketError("沒有這檔股票，請從選單選擇。")

    def delist(self, stock_id: str) -> int:
        """下市，以目前股價買回所有持股，回傳股東人數。"""
        stock = self.get(stock_id)
        if stock_id in self.live:
            raise MarketError("這檔股票還在 stocks.toml 裡。請先刪除它或清空 channel，重新啟動後再下市。")
        with self.db:
            for position in self._positions("stock_id = ?", stock_id):
                self._close(position, stock.price, "股票：下市平倉")
            rows = self.db.execute(
                "SELECT user_id, shares FROM stock_holdings WHERE stock_id = ? AND shares > 0", (stock_id,)
            ).fetchall()
            for user, shares in rows:
                self.wallet._change(stock.guild_id, user, stock.price * shares // 100, "股票：下市買回")
            for table in ("stock_orders", "stock_holdings", "stock_history", "stocks"):
                self.db.execute(f"DELETE FROM {table} WHERE stock_id = ?", (stock_id,))
        return len(rows)

    def update(self, stock_id: str, now: datetime, report: ChatReport | CasinoReport, noise: float | None = None) -> Stock:
        """noise 是隨機波動（%），不填則依設定隨機產生。"""
        stock, entry = self.get(stock_id), self.live[stock_id]
        # 以這一期的起點判斷交易日；新的交易日以前一日收盤價為基準
        day = trading_day(now - timedelta(minutes=UPDATE_MINUTES))
        base = stock.base if stock.day == day else stock.price
        if noise is None:
            noise = rng.uniform(-entry.rules["noise"], entry.rules["noise"])
        price = next_price(stock.price, base, (report.change(entry) + noise) / 100)
        with self.db:
            self.db.execute("UPDATE stocks SET price = ?, base = ?, day = ? WHERE stock_id = ?", (price, base, day, stock_id))
            self.db.execute("INSERT OR REPLACE INTO stock_history VALUES (?, ?, ?, ?)", (stock_id, int(now.timestamp()), price, json.dumps(report.details())))
        return self.get(stock_id)

    def history(self, stock_id: str, limit: int = 60) -> list[tuple[int, int, dict]]:
        """(時間, 股價, 那一期的統計)，由舊到新。"""
        rows = self.db.execute("SELECT at, price, details FROM stock_history WHERE stock_id = ? ORDER BY at DESC LIMIT ?", (stock_id, limit)).fetchall()
        return [(at, price, json.loads(details)) for at, price, details in rows[::-1]]

    def buy(self, guild: int, user: int, stock_id: str, shares: int, now: datetime) -> tuple[int, int]:
        """買進，回傳 (含手續費的花費, 手續費)。手續費也算在成本內。不足 1 元的部分無條件進位。"""
        stock = self._tradable(stock_id, now)
        with self.db:
            return self._buy(stock, guild, user, shares)

    def _buy(self, stock: Stock, guild: int, user: int, shares: int) -> tuple[int, int]:
        cost = -(-stock.price * shares // 100)
        fee = fee_for(cost)
        cost += fee
        self.wallet._change(guild, user, -cost, "股票：買進")
        self.db.execute(
            "INSERT INTO stock_holdings VALUES (?, ?, ?, ?, ?) ON CONFLICT (user_id, stock_id) "
            "DO UPDATE SET shares = shares + excluded.shares, cost = cost + excluded.cost",
            (guild, user, stock.stock_id, shares, cost),
        )
        return cost, fee

    def sell(self, guild: int, user: int, stock_id: str, shares: int, now: datetime) -> tuple[int, int]:
        """賣出，回傳 (收入, 損益)。不足 1 元的部分捨去。"""
        stock = self._tradable(stock_id, now)
        with self.db:
            return self._sell(stock, guild, user, shares)

    def _held(self, user: int, stock_id: str) -> tuple[int, int]:
        """(股數, 成本)"""
        return self.db.execute(
            "SELECT shares, cost FROM stock_holdings WHERE user_id = ? AND stock_id = ?", (user, stock_id)
        ).fetchone() or (0, 0)

    def _sell(self, stock: Stock, guild: int, user: int, shares: int) -> tuple[int, int]:
        held, cost = self._held(user, stock.stock_id)
        if shares > held:
            raise MarketError(f"持股不足，目前只有 {held:,} 股。")
        income, part = stock.price * shares // 100, cost * shares // held
        self.db.execute(
            "UPDATE stock_holdings SET shares = shares - ?, cost = cost - ? WHERE user_id = ? AND stock_id = ?",
            (shares, part, user, stock.stock_id),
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

    def add_plan(self, guild: int, user: int, stock_id: str, amount: int, every: int, now: datetime) -> str:
        """定期定額，同一檔股票只保留一筆，重複設定會取代。回傳第一次買進的日期。"""
        self._live(stock_id)
        first = days_later(trading_day(now), 1)
        with self.db:
            self.db.execute(
                "DELETE FROM stock_orders WHERE guild_id = ? AND user_id = ? AND stock_id = ? AND amount IS NOT NULL",
                (guild, user, stock_id),
            )
            self._check_room(guild, user)
            self.db.execute(
                "INSERT INTO stock_orders (guild_id, user_id, stock_id, amount, every, next_day) VALUES (?, ?, ?, ?, ?, ?)",
                (guild, user, stock_id, amount, every, first),
            )
        return first

    def add_target(self, guild: int, user: int, stock_id: str, price: int, shares: int | None, buying: bool = False) -> bool:
        """到價買進或賣出。目標高於現價（等它漲到）回傳 True，低於現價（等它跌到）回傳 False。"""
        stock = self._live(stock_id)
        held = self._held(user, stock_id)[0]
        if not buying and (not held or (shares or 0) > held):
            raise MarketError(f"持股不足，目前只有 {held:,} 股。")
        if price == stock.price:
            raise MarketError(f"目標價和目前股價相同（{money(price)} 元），請直接買賣。")
        self._check_room(guild, user)
        above = price > stock.price
        with self.db:
            self.db.execute(
                "INSERT INTO stock_orders (guild_id, user_id, stock_id, price, above, shares, buying) VALUES (?, ?, ?, ?, ?, ?, ?)",
                (guild, user, stock_id, price, above, shares, buying),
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
            if order.stock_id not in self.live:
                continue  # 暫停交易，恢復後再買
            stock = self.get(order.stock_id)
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
            notices.append(Notice(order.user_id, order.stock_id, text))
        return notices

    def run_targets(self, stock_id: str) -> list[Notice]:
        """股價更新後，執行已經到價的買賣委託，以目前股價成交。"""
        stock, notices = self.get(stock_id), []
        rows = self.db.execute(
            "SELECT * FROM stock_orders WHERE stock_id = ? AND price IS NOT NULL "
            "AND CASE WHEN above THEN ? >= price ELSE ? <= price END ORDER BY id", (stock_id, stock.price, stock.price)
        ).fetchall()
        for order in map(lambda row: Order(*row), rows):
            title = "🎯 停利" if order.above else "🛑 停損"
            with self.db:
                self.db.execute("DELETE FROM stock_orders WHERE id = ?", (order.id,))
                if order.buying:
                    notices.append(Notice(order.user_id, stock_id, self._buy_target(stock, order)))
                    continue
                held = self._held(order.user_id, stock_id)[0]
                shares = min(held, order.shares or held)
                if shares:
                    income, profit = self._sell(stock, order.guild_id, order.user_id, shares)
                    text = f"{title}賣出 **{shares:,}** 股，股價 {money(stock.price)} 元，收入 **{income:,}** 元（損益 {profit:+,}）"
                else:
                    text = f"{title}到價，但已經沒有持股，委託取消"
            notices.append(Notice(order.user_id, stock_id, text))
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
        self, guild: int, user: int, stock_id: str, side: int, margin: int, leverage: int, now: datetime
    ) -> tuple[Position, int]:
        """開倉，回傳 (倉位, 手續費)。手續費依保證金計算，另外收取。"""
        if margin <= 0 or not 1 <= leverage <= MAX_LEVERAGE:
            raise ValueError("保證金或槓桿超出範圍")
        stock = self._tradable(stock_id, now)
        limit = self.live[stock_id].rules["leverage"]
        if leverage > limit:
            raise MarketError(f"{stock.title}最高只能開 {limit} 倍槓桿。")
        room = MAX_MARGIN - sum(p.margin for p in self.positions(guild, user))
        if margin > room:
            raise MarketError(f"每人保證金合計最多 {MAX_MARGIN:,} 元，你還能投入 {room:,} 元。")
        fee = fee_for(margin)
        with self.db:
            self.wallet._change(guild, user, -margin - fee, "股票：開倉")
            number = self.db.execute(
                "INSERT INTO stock_positions (guild_id, user_id, stock_id, side, margin, leverage, entry) VALUES (?, ?, ?, ?, ?, ?, ?)",
                (guild, user, stock_id, side, margin, leverage, stock.price),
            ).lastrowid
        return Position(number, guild, user, stock_id, side, margin, leverage, stock.price), fee

    def close_position(self, guild: int, user: int, number: int, now: datetime) -> tuple[Position, int, int]:
        """平倉，回傳 (倉位, 拿回的金額, 損益)。"""
        found = self._positions("id = ? AND guild_id = ? AND user_id = ?", number, guild, user)
        if not found:
            raise MarketError("沒有這個倉位，請先用 `/股票 倉位` 查看編號。")
        stock = self._tradable(found[0].stock_id, now)
        with self.db:
            return found[0], *self._close(found[0], stock.price, "股票：平倉")

    def _close(self, position: Position, price: int, reason: str) -> tuple[int, int]:
        profit = position.profit(price)
        self.db.execute("DELETE FROM stock_positions WHERE id = ?", (position.id,))
        if position.margin + profit:
            self.wallet._change(position.guild_id, position.user_id, position.margin + profit, reason)
        return position.margin + profit, profit

    def run_liquidations(self, stock_id: str) -> list[Notice]:
        """股價更新後，強制平倉剩餘價值太低的倉位。"""
        stock, notices = self.get(stock_id), []
        for position in self._positions("stock_id = ?", stock_id):
            if position.must_close(stock.price):
                with self.db:
                    back, profit = self._close(position, stock.price, "股票：強制平倉")
                notices.append(Notice(
                    position.user_id, stock_id,
                    f"💥 強制平倉：{position.title}，股價 {money(position.entry)} → {money(stock.price)} 元，"
                    f"拿回 **{back:,}** 元（損益 {profit:+,}）",
                ))
        return notices

    def _tradable(self, stock_id: str, now: datetime) -> Stock:
        if not is_open(now):
            raise MarketError("現在休市，交易時間為每天 12:00 到 24:00。")
        return self._live(stock_id)

    def _live(self, stock_id: str) -> Stock:
        stock = self.get(stock_id)
        if stock_id not in self.live:
            raise MarketError(f"{stock.title}目前暫停交易。")
        return stock

    def holdings(self, guild: int, user: int):
        return self.db.execute(
            "SELECT h.stock_id, h.shares, h.cost, s.price FROM stock_holdings h JOIN stocks s USING (stock_id) "
            "WHERE h.guild_id = ? AND h.user_id = ? AND h.shares > 0", (guild, user)
        ).fetchall()
