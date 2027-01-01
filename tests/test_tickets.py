import asyncio
import json
from collections import Counter
from datetime import datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from president_bot.cogs import tickets
from president_bot.games import lottery as lo
from president_bot.games import scratch
from president_bot.stores import LotteryStore, ScratchStore
from president_bot.wallet import STARTING_BALANCE as START
from president_bot.wallet import TAIPEI, InsufficientFunds, Wallet

P, L, D = (lo.LOTTERIES[n] for n in ("威力彩", "大樂透", "今彩539"))


@pytest.fixture
def wallet():
    w = Wallet(":memory:")
    yield w
    w.close()


def at(*args):
    return datetime(*args, tzinfo=TAIPEI)


def test_scratch_returns():
    for e in scratch.EDITIONS.values():
        assert 0.6 < sum(k * v for k, v in e.prizes.items()) / e.tickets / e.price < 0.75


@pytest.mark.parametrize("edition", scratch.EDITIONS.values(), ids=lambda e: e.name)
def test_card_matches_prize(edition):
    for prize in [0, *edition.prizes] * 20:
        card = scratch.make_card(edition, prize)
        cells = card.cells
        if edition.style == "相同金額":
            triples = [v for v, n in Counter(cells).items() if n >= 3]
            assert triples == ([f"{prize:,}"] if prize else [])
        elif edition.style == "對號碼":
            winning = [card.header.split("**")[i] for i in (1, 3)]
            assert [c.split("｜")[1] for c in cells if c[:2] in winning] == ([f"{prize:,}"] if prize else [])
        elif edition.style == "比大小":
            won = []
            for c in cells:
                you, rest = c[2:].split("：莊 ")
                dealer, amount = rest.split("｜")
                if int(you) > int(dealer):
                    won.append(amount)
            assert won == ([f"{prize:,}"] if prize else [])
        else:
            assert sum(all(cells[i] == "⭐" for i in line) for line in scratch.LINES) == bool(prize)
            assert not prize or f"{prize:,}" in card.header


def test_scratch_edition_sells_out_exactly(wallet, monkeypatch):
    small = scratch.Edition("測試", 10, 20, {50: 2, 10: 5}, "相同金額")
    store = ScratchStore(wallet)
    won = Counter(store.buy(1, 2, small) for _ in range(20))
    assert won == {50: 2, 10: 5, 0: 13}
    assert wallet.balance(1, 2) == START - 200 + 150
    assert sum(store.stock(1, small).values()) == 20  # 售完後推出新的一批


def test_scratch_without_money_keeps_stock(wallet):
    store, e = ScratchStore(wallet), scratch.EDITIONS["超級紅包"]
    with pytest.raises(InsufficientFunds):
        store.buy(1, 2, e)
    assert store.stock(1, e) == scratch.full_stock(e)


def test_scratch_view(wallet):
    async def run():
        e = scratch.EDITIONS["大三元"]
        it = SimpleNamespace(user=SimpleNamespace(id=2), response=AsyncMock(), edit_original_response=AsyncMock())
        view = tickets.ScratchView(it, e, 500, 900)
        await view.children[0].callback(it)
        assert "中獎 **" not in it.response.edit_message.await_args.kwargs["embed"].description
        await view.on_timeout()
        assert "500" in it.edit_original_response.await_args.kwargs["embed"].description and view.is_finished()

    asyncio.run(run())


def test_next_draw():
    # 2027-01-01 是星期五
    assert lo.next_draw(L, at(2027, 1, 1, 19, 59)) == "2027-01-01"
    assert lo.next_draw(L, at(2027, 1, 1, 20, 0)) == "2027-01-05"
    assert lo.next_draw(P, at(2027, 1, 1, 12)) == "2027-01-04"
    assert lo.next_draw(D, at(2027, 1, 2, 21)) == "2027-01-04"  # 星期日不開獎


def test_tiers():
    d, s = [1, 2, 3, 4, 5, 6], 7
    def t(g, mine, sp=0):
        return lo.tier(g, mine, sp, d, s)
    assert [t(P, d, 7), t(P, d, 1), t(P, [1, 9, 10, 11, 12, 13], 7), t(P, [1, 2, 9, 10, 11, 12], 1)] == ["頭獎", "貳獎", "普獎", None]
    assert [t(L, d), t(L, [1, 2, 3, 4, 5, 7]), t(L, [1, 2, 3, 4, 5, 9])] == ["頭獎", "貳獎", "參獎"]
    assert [t(L, [1, 2, 7, 9, 10, 11]), t(L, [1, 2, 3, 9, 10, 11]), t(L, [1, 2, 9, 10, 11, 12])] == ["柒獎", "普獎", None]
    assert lo.tier(D, [1, 2, 9, 10, 11], 0, [1, 2, 3, 4, 5], 0) == "肆獎"


def test_parse():
    assert lo.parse(P, "6 5 4 3 2 1 + 8") == ([1, 2, 3, 4, 5, 6], 8)
    assert lo.parse(D, "1,2，3 4 5") == ([1, 2, 3, 4, 5], 0)
    for g, text in ((P, "1 2 3 4 5 6"), (P, "1 2 3 4 5 6 9"), (L, "1 1 2 3 4 5"), (L, "1 2 3 4 5 50"), (D, "a b c d e")):
        with pytest.raises(ValueError):
            lo.parse(g, text)


def test_pool_split_and_rollover():
    each, pools = lo.prizes(P, {"玖獎": 2}, 10_000, {"頭獎": 100})
    assert each == {"玖獎": 100}
    assert pools == {"頭獎": 100 + int(5_300 * 0.89), "貳獎": 583}
    each, pools = lo.prizes(P, {"頭獎": 2}, 10_000, {"頭獎": 101_105})
    assert each["頭獎"] == (101_105 + 4_895) // 2 and pools["頭獎"] == 0
    assert lo.prizes(L, {"伍獎": 9}, 50, {})[1] == dict.fromkeys(L.shares, 0)
    assert lo.prizes(D, {"頭獎": 3}, 0, {})[0]["頭獎"] == 8_000_000
    assert lo.prizes(D, {"頭獎": 4}, 0, {})[0]["頭獎"] == 6_000_000


def test_lottery_buy_draw_once(wallet):
    store = LotteryStore(wallet)
    now = at(2027, 1, 1, 12)
    store.buy(1, 2, D, [([1, 2, 3, 4, 5], 0), ([1, 2, 30, 31, 32], 0)], now)
    store.buy(1, 3, D, [([20, 21, 22, 23, 24], 0)], now)
    assert store.due(at(2027, 1, 1, 20, 29)) == []
    assert store.due(at(2027, 1, 3, 9)) == [(1, "今彩539", "2027-01-01")]  # 離線後補開
    _, _, winners = store.draw(1, "今彩539", "2027-01-01", ([1, 2, 3, 4, 39], 0))
    assert sorted(winners) == [(2, "肆獎", 50), (2, "貳獎", 20_000)]
    assert wallet.balance(1, 2) == START - 100 + 20_050 and wallet.balance(1, 3) == START - 50
    assert store.due(at(2027, 1, 3, 9)) == []
    assert json.loads(store.history(1, "今彩539")[0][1]) == [1, 2, 3, 4, 39]


def test_announce(wallet):
    async def run():
        bot = MagicMock(wallet=wallet)
        bot.get_channel.return_value.send = AsyncMock()
        cog = tickets.Tickets(bot)
        await cog.announce(1, "大樂透", "2027-01-01", ([1, 2, 3, 4, 5, 6], 7, []))
        bot.get_channel.return_value.send.assert_not_called()
        cog.settings.set(1, "lottery_channel", "55")
        await cog.announce(1, "大樂透", "2027-01-01", ([1, 2, 3, 4, 5, 6], 7, [(2, "普獎", 400)]))
        text = bot.get_channel.return_value.send.await_args.kwargs["embed"].description
        assert "01 02 03 04 05 06 ＋ 07" in text and "400" in text

    asyncio.run(run())
