from datetime import datetime

import pytest

from president_bot.wallet import DAILY_REWARD, STARTING_BALANCE, TAIPEI, InsufficientFunds, Wallet


@pytest.fixture
def wallet():
    w = Wallet(":memory:")
    yield w
    w.close()


def test_bet_settles_once(wallet):
    bet = wallet.place_bet(1, 2, 300, "測試")
    assert wallet.balance(1, 2) == STARTING_BALANCE - 300
    assert wallet.settle(bet, 600)
    assert not wallet.settle(bet, 600)
    assert wallet.balance(1, 2) == STARTING_BALANCE + 300


def test_cannot_overspend(wallet):
    with pytest.raises(InsufficientFunds):
        wallet.place_bet(1, 2, STARTING_BALANCE + 1, "測試")
    assert wallet.balance(1, 2) == STARTING_BALANCE
    assert wallet.refund_open_bets() == 0


def test_guilds_are_separate(wallet):
    wallet.place_bet(1, 2, 100, "測試")
    assert wallet.balance(9, 2) == STARTING_BALANCE


def test_daily_resets_at_taipei_midnight(wallet):
    late = datetime(2027, 1, 1, 23, 59, tzinfo=TAIPEI)
    assert wallet.claim_daily(1, 2, late)
    assert not wallet.claim_daily(1, 2, late)
    assert wallet.claim_daily(1, 2, datetime(2027, 1, 2, 0, 0, tzinfo=TAIPEI))
    assert wallet.balance(1, 2) == STARTING_BALANCE + 2 * DAILY_REWARD


def test_restart_refunds_open_bets(tmp_path):
    path = tmp_path / "bot.db"
    first = Wallet(path)
    first.place_bet(1, 2, 400, "測試")
    first.close()
    second = Wallet(path)
    assert second.refund_open_bets() == 1
    assert second.balance(1, 2) == STARTING_BALANCE
    second.close()


def test_transfer(wallet):
    assert wallet.transfer(1, 2, 3, 400) == 20
    assert (wallet.balance(1, 2), wallet.balance(1, 3)) == (STARTING_BALANCE - 420, STARTING_BALANCE + 400)
    with pytest.raises(InsufficientFunds):
        wallet.transfer(1, 2, 3, 560)  # 只夠付本金，不夠付手續費
    for receiver, amount in ((2, 10), (3, 0), (3, -50)):
        with pytest.raises(ValueError):
            wallet.transfer(1, 2, receiver, amount)
    assert (wallet.balance(1, 2), wallet.balance(1, 3)) == (STARTING_BALANCE - 420, STARTING_BALANCE + 400)
