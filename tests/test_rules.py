import math

import pytest

from president_bot.games import casino as c


def card(rank):
    return (rank, "♠")


def test_payout_is_exact():
    assert c.payout(100, 115) == 115
    assert c.payout(3, 195) == 5


def test_instant_games_favour_house_slightly():
    weights = {s: v[0] / 100 for s, v in c.SLOT_SYMBOLS.items()}
    assert sum(weights.values()) == pytest.approx(1)
    slots = len(c.SLOT_LINES) * sum(w**3 * c.SLOT_SYMBOLS[s][1] for s, w in weights.items())
    n = len(c.PLINKO_BINS) - 1
    plinko = sum(math.comb(n, k) * m for k, m in enumerate(c.PLINKO_BINS)) / 2**n
    wheel = sum(m * size for m, size in c.WHEEL) / sum(size for _, size in c.WHEEL)
    for rtp in (slots, plinko, wheel):
        assert 93 <= rtp < 100


@pytest.mark.parametrize("mines", range(1, 20))
def test_mines_never_favour_player(mines):
    last = 0
    for k in range(1, 20 - mines + 1):
        game = c.Mines(mines, mines=frozenset(range(20 - mines, 20)))
        game.opened = set(range(k))
        survive = math.comb(20 - mines, k) / math.comb(20, k)
        assert survive * game.multiplier <= 97 + 1e-9
        assert game.multiplier >= last
        last = game.multiplier
    assert game.completed


def test_mines_explosion():
    game = c.Mines(1, mines=frozenset({3}))
    assert game.open(0) and not game.open(3)
    assert game.exploded == 3


def test_elevator_return():
    chance = 1.0
    for floor in range(2, c.ELEVATOR_TOP + 1):
        chance *= c.ELEVATOR_CHANCES[floor - 2] / 100
        assert 95 < chance * c.elevator_multiplier(floor) <= 97 + 1e-9


def test_rocket():
    assert c.rocket_multiplier(0) == 100
    assert c.rocket_multiplier(c.rocket_flight_time(250)) in (249, 250)
    points = [c.rocket_crash_point() for _ in range(50_000)]
    assert min(points) >= 100
    assert sum(p > 200 for p in points) / len(points) == pytest.approx(0.48, abs=0.02)


def test_baccarat_natural_stops_drawing():
    r = c.play_baccarat([card("9"), card("2"), card("K"), card("3")])
    assert (len(r.player), len(r.banker), r.winner) == (2, 2, "閒家")


def test_baccarat_banker_three_stands_on_eight():
    r = c.play_baccarat([card("2"), card("3"), card("K"), card("K"), card("8")])
    assert (c.hand_total(r.player), len(r.banker), r.winner) == (0, 2, "莊家")


def test_baccarat_player_stands_banker_draws():
    r = c.play_baccarat([card("6"), card("5"), card("K"), card("K"), card("A")])
    assert (len(r.player), len(r.banker), r.winner) == (2, 3, "和局")


def test_baccarat_banker_table():
    draws = {t: {x for x in range(10) if c.banker_draws(t, x)} for t in range(8)}
    assert draws[2] == set(range(10))
    assert draws[3] == set(range(10)) - {8}
    assert draws[4] == set(range(2, 8))
    assert draws[5] == set(range(4, 8))
    assert draws[6] == {6, 7}
    assert draws[7] == set()


def test_baccarat_payout():
    assert c.baccarat_payout("和局", 10, 20, 5) == 75
    assert c.baccarat_payout("閒家", 10, 20, 5) == 20
    assert c.baccarat_payout("莊家", 10, 20, 5) == 39


def test_more_mines_pay_more():
    first = [c.Mines(n).multiplier_at(1) for n in range(1, 20)]
    assert first == sorted(set(first))


def test_slots_lines_add_up():
    assert c.slots_multiplier(["💎"] * 9) == 8 * 5_000
    assert c.slots_multiplier(list("🍒🍒🍒🍋🍊🔔⭐🍋🍊")) == 150
    assert c.slots_multiplier(list("🍒🍋🍊🍋🍒🍊🍊🔔🍒")) == 150  # 斜線
    assert c.slots_multiplier(list("🍒🍋🍒🍋🍒🍋🍋🍒🍋")) == 0
