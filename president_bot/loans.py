"""貸款。年利率 109.5%，也就是每天 0.3% 單利，台灣時間 00:00 計息。

金額以 1/1000 元儲存，每天的利息才不會因為進位而失準。
"""

from datetime import date, datetime
from typing import NamedTuple

from .wallet import TAIPEI, UserError, Wallet

YEARLY_RATE = "109.5%"
DAILY_PER_MILLE = 3  # 109.5% / 365 = 0.3%
MAX_LOAN = 10_000

SCHEMA = """
CREATE TABLE IF NOT EXISTS loans (
    guild_id INTEGER NOT NULL, user_id INTEGER NOT NULL,
    principal INTEGER NOT NULL, interest INTEGER NOT NULL, accrued_on TEXT NOT NULL,
    PRIMARY KEY (guild_id, user_id)
);
"""


class LoanError(UserError):
    pass


class Debt(NamedTuple):
    principal: int = 0  # 單位都是 1/1000 元
    interest: int = 0

    @property
    def owed(self) -> int:
        """還清需要的金額，不足 1 元以 1 元計。"""
        return -(-(self.principal + self.interest) // 1000)

    @property
    def daily(self) -> float:
        return self.principal * DAILY_PER_MILLE / 1_000_000


class Loans:
    def __init__(self, wallet: Wallet):
        self.wallet, self.db = wallet, wallet.db
        self.db.executescript(SCHEMA)

    def debt(self, guild: int, user: int, now: datetime | None = None) -> Debt:
        """目前的欠款，含到今天為止的利息。"""
        row = self.db.execute(
            "SELECT principal, interest, accrued_on FROM loans WHERE guild_id = ? AND user_id = ?", (guild, user)
        ).fetchone()
        if row is None:
            return Debt()
        principal, interest, since = row
        days = max(0, (self._today(now) - date.fromisoformat(since)).days)
        return Debt(principal, interest + principal * DAILY_PER_MILLE * days // 1000)

    def borrow(self, guild: int, user: int, amount: int, now: datetime | None = None) -> Debt:
        if amount <= 0:
            raise ValueError("金額必須大於 0")
        old = self.debt(guild, user, now)
        room = MAX_LOAN - -(-old.principal // 1000)
        if amount > room:
            raise LoanError(f"每人最多借 {MAX_LOAN:,} 元，你還能借 {room:,} 元。")
        debt = Debt(old.principal + amount * 1000, old.interest)
        with self.db:
            self._save(guild, user, debt, now)
            self.wallet._change(guild, user, amount, "貸款：借款")
        return debt

    def repay(self, guild: int, user: int, amount: int | None = None, now: datetime | None = None) -> tuple[int, Debt]:
        """還款，先抵利息再抵本金。amount 為 None 或超過欠款時只收欠款金額。回傳 (實付, 剩餘欠款)。"""
        old = self.debt(guild, user, now)
        if not old.owed:
            raise LoanError("你目前沒有貸款。")
        paid = old.owed if amount is None else min(amount, old.owed)
        if paid <= 0:
            raise ValueError("金額必須大於 0")
        to_interest = min(paid * 1000, old.interest)
        debt = Debt(max(0, old.principal - (paid * 1000 - to_interest)), old.interest - to_interest)
        with self.db:
            self.wallet._change(guild, user, -paid, "貸款：還款")
            self._save(guild, user, debt, now)
        return paid, debt

    def _save(self, guild: int, user: int, debt: Debt, now: datetime | None) -> None:
        if not debt.owed:
            self.db.execute("DELETE FROM loans WHERE guild_id = ? AND user_id = ?", (guild, user))
            return
        self.db.execute(
            "INSERT OR REPLACE INTO loans VALUES (?, ?, ?, ?, ?)",
            (guild, user, debt.principal, debt.interest, self._today(now).isoformat()),
        )

    @staticmethod
    def _today(now: datetime | None) -> date:
        return (now or datetime.now(TAIPEI)).astimezone(TAIPEI).date()
