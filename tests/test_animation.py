import io

import pytest
from PIL import Image

from president_bot.games import animation as a
from president_bot.games import casino as c
from president_bot.games import wheel_image as w


def test_slots_columns_stop_in_order():
    grid = ["💎", "⭐", "🍒"] * 3
    frames = a.slots(grid)
    for stopped, (text, _) in zip((0, 0, 1, 2), frames):
        for row in text.splitlines()[:3]:
            assert row[2:].split()[:stopped] == grid[:stopped]


def test_plinko_ball_lands_in_result_bin():
    for path in ([0] * 12, [1] * 12, [0, 1] * 6):
        last = a.plinko_board(path, 12).splitlines()[-2]
        assert last.index("O") == sum(path) * 2
        assert all(text.count("O") == 1 for text, _ in a.plinko(path))


def test_lucky_blocks_match_odds():
    sizes = {}
    for m, (_, size, _) in zip(w.LUCKY_BLOCKS, w.LUCKY):
        sizes[m] = sizes.get(m, 0) + size
    assert sizes == pytest.approx(dict(c.WHEEL))
    assert sorted(w.POCKETS) == list(range(37))


@pytest.mark.parametrize("segments,index", [(w.ROULETTE, 0), (w.ROULETTE, 20), (w.LUCKY, 11), (w.LUCKY, 4)])
def test_wheel_stops_under_pointer(segments, index):
    angle = w.stop_angle(segments, index)
    edge = [sum(s[1] for s in segments[:i]) for i in (index, index + 1)]
    total = sum(s[1] for s in segments)
    assert edge[0] / total * 360 < angle < edge[1] / total * 360
    # 指針正下方的顏色要等於該區塊
    pixel = w._frame(segments, angle).getpixel((w.SIZE // 2, 66))
    assert pixel == pytest.approx(w.ImageColor.getrgb(segments[index][2]), abs=40)


def test_wheel_gif():
    gif, still = w.spin_roulette(17)
    image = Image.open(io.BytesIO(gif))
    assert image.n_frames > 30 and len(gif) < 6_000_000 and "loop" not in image.info
    assert Image.open(io.BytesIO(still)).size == (w.SIZE, w.SIZE)


def test_baccarat_deals_every_card():
    for _ in range(200):
        r = c.play_baccarat()
        assert a.baccarat_table(r.player, r.banker) in a.baccarat(r)[-1][0]


def test_rocket_stays_in_frame():
    for m in (100, 250, 1_000, 100_000):
        assert len(a.rocket(m)) == len(a.rocket(100))


def test_animations_stay_short():
    r = c.play_baccarat()
    for frames in (a.coin(), a.slots(["🍒"] * 9), a.plinko([0] * 12), a.baccarat(r)):
        assert sum(s for _, s in frames) <= 6
