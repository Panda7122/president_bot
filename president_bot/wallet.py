"""虛擬貨幣錢包。

所有操作都是同步的短交易，在事件迴圈中不會互相穿插。
下注時先扣款並留下一筆 open_bets，結算時才刪除；
若機器人中途當掉，下次啟動會把未結算的賭注退回。
"""

import logging
import sqlite3
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path

log = logging.getLogger(__name__)
TAIPEI = timezone(timedelta(hours=8))
STARTING_BALANCE = 1_000
DAILY_REWARD = 500

SCHEMA = """
CREATE TABLE IF NOT EXISTS wallets (
    guild_id   INTEGER NOT NULL,
    user_id    INTEGER NOT NULL,
    balance    INTEGER NOT NULL CHECK (balance >= 0),
    last_daily TEXT,
    PRIMARY KEY (guild_id, user_id)
);
CREATE TABLE IF NOT EXISTS open_bets (
    id       INTEGER PRIMARY KEY AUTOINCREMENT,
    guild_id INTEGER NOT NULL,
    user_id  INTEGER NOT NULL,
    amount   INTEGER NOT NULL CHECK (amount > 0),
    game     TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS ledger (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    guild_id   INTEGER NOT NULL,
    user_id    INTEGER NOT NULL,
    delta      INTEGER NOT NULL,
    reason     TEXT NOT NULL,
    created_at TEXT NOT NULL
);
"""


FEE_PERCENT = 5  # 轉帳與買進股票的手續費


def fee_for(amount: int) -> int:
    """手續費，不足 1 元以 1 元計，所以拆成多筆不會比較便宜。"""
    return -(-amount * FEE_PERCENT // 100)


class UserError(Exception):
    """可以直接顯示給使用者的錯誤，由 bot.py 統一回覆。"""


class InsufficientFunds(UserError):
    def __init__(self, balance: int):
        super().__init__(f"餘額不足，目前只有 {balance:,} 元。")
        self.balance = balance


@dataclass(frozen=True)
class GameResult:
    """一筆賭注的結果，賭場股票用來計算股價。"""

    channel: int
    user: int
    game: str
    stake: int
    payout: int


class Wallet:
    def __init__(self, path: Path | str):
        if str(path) != ":memory:":
            Path(path).parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(path)
        self.db.executescript(SCHEMA)
        self.watchers: list[Callable[[GameResult], None]] = []
        self._channels: dict[int, int] = {}  # 賭注在哪個頻道下的。重新啟動會全部退款，不用存檔

    def close(self) -> None:
        self.db.close()

    def _ensure(self, guild: int, user: int) -> None:
        self.db.execute(
            "INSERT OR IGNORE INTO wallets (guild_id, user_id, balance) VALUES (?, ?, ?)",
            (guild, user, STARTING_BALANCE),
        )

    def _change(self, guild: int, user: int, delta: int, reason: str) -> None:
        self._ensure(guild, user)
        changed = self.db.execute(
            "UPDATE wallets SET balance = balance + ? "
            "WHERE guild_id = ? AND user_id = ? AND balance + ? >= 0",
            (delta, guild, user, delta),
        ).rowcount
        if not changed:
            raise InsufficientFunds(self._balance(guild, user))
        self.db.execute(
            "INSERT INTO ledger (guild_id, user_id, delta, reason, created_at) VALUES (?, ?, ?, ?, ?)",
            (guild, user, delta, reason, datetime.now(timezone.utc).isoformat()),
        )

    def _balance(self, guild: int, user: int) -> int:
        row = self.db.execute(
            "SELECT balance FROM wallets WHERE guild_id = ? AND user_id = ?", (guild, user)
        ).fetchone()
        return row[0] if row else STARTING_BALANCE

    def balance(self, guild: int, user: int) -> int:
        with self.db:
            self._ensure(guild, user)
            return self._balance(guild, user)

    def claim_daily(self, guild: int, user: int, now: datetime | None = None, bonus: int = 0) -> bool:
        """領取每日簽到，以台灣時間換日。今天已領過則回傳 False。bonus 為城市銀行的加成。"""
        today = (now or datetime.now(TAIPEI)).astimezone(TAIPEI).date().isoformat()
        with self.db:
            self._ensure(guild, user)
            changed = self.db.execute(
                "UPDATE wallets SET last_daily = ? "
                "WHERE guild_id = ? AND user_id = ? AND (last_daily IS NULL OR last_daily < ?)",
                (today, guild, user, today),
            ).rowcount
            if changed:
                self._change(guild, user, DAILY_REWARD + bonus, "每日簽到")
        return bool(changed)

    def top(self, guild: int, limit: int = 10) -> list[tuple[int, int]]:
        return self.db.execute(
            "SELECT user_id, balance FROM wallets WHERE guild_id = ? "
            "ORDER BY balance DESC, user_id LIMIT ?",
            (guild, limit),
        ).fetchall()

    def transfer(self, guild: int, sender: int, receiver: int, amount: int) -> int:
        """轉帳並回傳手續費。對方收到全額，手續費由付款人另外負擔。兩邊的變動在同一筆交易內，不會只扣款或只入帳。"""
        if amount <= 0:
            raise ValueError("金額必須大於 0")
        if sender == receiver:
            raise ValueError("不能轉帳給自己")
        fee = fee_for(amount)
        with self.db:
            self._change(guild, sender, -amount - fee, f"轉帳給 {receiver}（含手續費 {fee}）")
            self._change(guild, receiver, amount, f"收到 {sender} 的轉帳")
        return fee

    def place_bet(self, guild: int, user: int, amount: int, game: str, channel: int | None = None) -> int:
        """channel 是賭博遊戲所在的頻道，結算時會通知 watchers。"""
        if amount <= 0:
            raise ValueError("賭注必須大於 0")
        with self.db:
            self._change(guild, user, -amount, f"{game}：下注")
            bet_id = self.db.execute(
                "INSERT INTO open_bets (guild_id, user_id, amount, game) VALUES (?, ?, ?, ?)",
                (guild, user, amount, game),
            ).lastrowid
        if channel:
            self._channels[bet_id] = channel
        return bet_id

    def settle(self, bet_id: int, payout: int) -> bool:
        """結算賭注，payout 含本金。同一筆只會結算一次，重複呼叫回傳 False。"""
        if payout < 0:
            raise ValueError("派彩不能是負數")
        with self.db:
            row = self.db.execute(
                "DELETE FROM open_bets WHERE id = ? RETURNING guild_id, user_id, game, amount", (bet_id,)
            ).fetchone()
            if row is None:
                return False
            guild, user, game, amount = row
            if payout:
                self._change(guild, user, payout, f"{game}：派彩")
        if channel := self._channels.pop(bet_id, None):
            self.report(GameResult(channel, user, game, amount, payout))
        return True

    def report(self, result: GameResult) -> None:
        """通知賭博結果。統計出錯不能影響已經完成的結算。"""
        for watcher in self.watchers:
            try:
                watcher(result)
            except Exception:
                log.exception("無法統計賭博結果")

    def refund_open_bets(self) -> int:
        """退回所有未結算的賭注，只在啟動時呼叫。"""
        with self.db:
            rows = self.db.execute(
                "DELETE FROM open_bets RETURNING guild_id, user_id, amount, game"
            ).fetchall()
            for guild, user, amount, game in rows:
                self._change(guild, user, amount, f"{game}：中斷退款")
        return len(rows)
