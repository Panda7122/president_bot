import asyncio
from datetime import datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from president_bot.cogs.economy import Economy
from president_bot.loans import Debt, LoanError, Loans
from president_bot.wallet import STARTING_BALANCE as START
from president_bot.wallet import TAIPEI, InsufficientFunds, Wallet


@pytest.fixture
def loans():
    w = Wallet(":memory:")
    yield Loans(w)
    w.close()


def at(year, month, day, hour=12):
    return datetime(year, month, day, hour, tzinfo=TAIPEI)


def test_yearly_rate(loans):
    loans.borrow(1, 2, 10_000, at(2027, 1, 1))
    assert loans.wallet.balance(1, 2) == START + 10_000
    assert loans.debt(1, 2, at(2027, 1, 1, 23)).owed == 10_000
    assert loans.debt(1, 2, at(2027, 1, 2, 0)).owed == 10_030
    assert loans.debt(1, 2, at(2028, 1, 1)).owed == 20_950  # 365 天剛好 109.5%


def test_small_loan_interest_is_not_lost(loans):
    loans.borrow(1, 2, 1, at(2027, 1, 1))
    for day in range(2, 12):  # 每天還錢以外的動作都不能讓零頭消失
        loans.borrow(1, 2, 1, at(2027, 1, day))
    assert loans.debt(1, 2, at(2027, 1, 11)) == Debt(11_000, 3 * sum(range(1, 11)))


def test_limit_and_repay(loans):
    loans.borrow(1, 2, 8_000, at(2027, 1, 1))
    with pytest.raises(LoanError, match="還能借 2,000"):
        loans.borrow(1, 2, 2_001, at(2027, 1, 1))
    now = at(2027, 1, 11)  # 利息 240
    assert loans.repay(1, 2, 100, now) == (100, Debt(8_000_000, 140_000))
    assert loans.repay(1, 2, 1_140, now) == (1_140, Debt(7_000_000, 0))
    loans.wallet._change(1, 2, -7_000, "測試")
    with pytest.raises(InsufficientFunds):
        loans.repay(1, 2, None, now)
    assert loans.debt(1, 2, now).owed == 7_000
    loans.wallet._change(1, 2, 7_000, "測試")
    assert loans.repay(1, 2, 99_999, now) == (7_000, Debt())
    with pytest.raises(LoanError, match="沒有貸款"):
        loans.repay(1, 2, None, now)


def test_debtor_cannot_transfer(loans):
    async def send():
        it = SimpleNamespace(guild_id=1, user=SimpleNamespace(id=2, mention=""), response=AsyncMock())
        await cog.transfer.callback(cog, it, SimpleNamespace(id=3, bot=False, mention=""), 100)
        return it.response.send_message.await_args.args[0]

    cog = Economy(SimpleNamespace(wallet=loans.wallet))
    loans.borrow(1, 2, 500)
    assert "不能轉帳" in asyncio.run(send()) and loans.wallet.balance(1, 3) == START
    loans.repay(1, 2)
    assert "轉給" in asyncio.run(send()) and loans.wallet.balance(1, 3) == START + 100
