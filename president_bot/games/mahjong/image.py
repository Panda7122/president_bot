"""麻將牌與牌桌圖片。"""

import io
from functools import lru_cache

from PIL import Image, ImageDraw

from ..boards.base import font
from .table import Round
from .tiles import FLOWERS, NAMES, NUMBERS, WINDS, kind

TABLE, ACTIVE = "#1e6b45", "#2c8a5b"
RED, GREEN, BLUE, BLACK = "#c62828", "#1b7a3d", "#1f4fa3", "#1c1c1c"
W, H = 120, 168  # 先畫大張再縮小，邊緣比較平滑

# 每種數量的圖案位置，以牌面內部的比例表示
L, C, R = 0.24, 0.5, 0.76
DOTS = {
    1: [(C, C)], 2: [(C, 0.25), (C, 0.75)], 3: [(L, 0.2), (C, C), (R, 0.8)], 4: [(x, y) for y in (0.25, 0.75) for x in (L, R)],
    5: [(L, 0.2), (R, 0.2), (C, C), (L, 0.8), (R, 0.8)], 6: [(x, y) for y in (0.18, 0.55, 0.85) for x in (L, R)],
    7: [(L, 0.12), (C, 0.22), (R, 0.32)] + [(x, y) for y in (0.6, 0.86) for x in (L, R)],
    8: [(x, y) for y in (0.14, 0.38, 0.62, 0.86) for x in (L, R)], 9: [(x, y) for y in (0.17, C, 0.83) for x in (L, C, R)],
}
STICKS = {
    **{n: DOTS[n] for n in (1, 2, 4, 5, 9)}, 3: [(C, 0.25), (L, 0.75), (R, 0.75)], 6: [(x, y) for y in (0.25, 0.75) for x in (L, C, R)],
    7: [(C, 0.17)] + [(x, y) for y in (0.5, 0.83) for x in (L, C, R)],
    8: [(x, y) for y in (0.17, 0.83) for x in (L, C, R)] + [(L, 0.5), (R, 0.5)],
}


@lru_cache(None)
def face(k: int | None, width: int) -> Image.Image:
    """一張牌，k 為 None 時是牌背。"""
    image = Image.new("RGBA", (W, H))
    d = ImageDraw.Draw(image)
    box = (1, 1, W - 2, H - 2)
    if k is None:
        d.rounded_rectangle(box, 14, fill="#d98e2b", outline="#8a5716", width=4)
    else:
        d.rounded_rectangle(box, 14, fill="#fffdf4", outline="#8c8878", width=3)
        text = lambda xy, t, size, color: d.text(xy, t, font=font("board.otf", size), fill=color, anchor="mm")
        if k < 27:
            n = k % 9 + 1
            # 左上角的小數字方便在手機上辨認
            d.text((9, 4), str(n), font=font("board.otf", 30), fill="#77705c", anchor="la")
        if k < 9:
            text((W / 2 + 6, 58), NUMBERS[k], 66, BLACK)
            text((W / 2, 122), "萬", 66, RED)
        elif k < 27:
            spots = (DOTS if k < 18 else STICKS)[n]
            size = {1: 38, 2: 26, 3: 21}.get(n, 17 if n < 8 else 15)
            for i, (x, y) in enumerate(spots):
                x, y = 18 + x * (W - 30), 30 + y * (H - 44)
                if k < 18:
                    color = (BLUE, RED, GREEN)[i % 3] if n != 1 else RED
                    d.ellipse((x - size, y - size, x + size, y + size), fill=color)
                    d.ellipse((x - size * 0.6, y - size * 0.6, x + size * 0.6, y + size * 0.6), outline="#fffdf4", width=4)
                else:
                    tall = {1: 52, 2: 28}.get(n, 24 if n in (3, 4, 5, 6) else 18)
                    wide = 13 if n == 1 else 8
                    color = RED if (n, i) in ((1, 0), (5, 2), (7, 0), (9, 1), (9, 4), (9, 7)) else GREEN
                    d.rounded_rectangle((x - wide, y - tall, x + wide, y + tall), 7, fill=color)
                    d.line((x, y - tall + 7, x, y + tall - 7), fill="#fffdf4", width=3)
        elif k < 31:
            text((W / 2, H / 2), NAMES[k], 92, BLACK)
        elif k == 31:
            d.rounded_rectangle((24, 28, W - 25, H - 29), 6, outline=BLUE, width=8)
        elif k < 34:
            text((W / 2, H / 2), NAMES[k], 92, GREEN if k == 32 else RED)
        else:
            text((W / 2, H / 2 + 12), FLOWERS[k - 34], 80, RED if k < 38 else GREEN)
            d.text((9, 4), str((k - 34) % 4 + 1), font=font("board.otf", 30), fill=BLUE, anchor="la")
    return image.resize((width, width * H // W), Image.LANCZOS)


def paste(image: Image.Image, k: int | None, x: int, y: int, width: int, sideways: bool = False) -> int:
    """貼上一張牌，回傳占用的寬度。"""
    tile = face(k, width)
    if sideways:
        tile = tile.rotate(90, expand=True)
        y += width * H // W - tile.height
    image.paste(tile, (x, y), tile)
    return tile.width


def to_png(image: Image.Image) -> bytes:
    buffer = io.BytesIO()
    image.save(buffer, "PNG")
    return buffer.getvalue()


def draw_meld(image, meld, x: int, y: int, width: int) -> int:
    for i, tile in enumerate(meld.tiles):
        x += paste(image, None if meld.type == "closed" and i in (0, 3) else kind(tile), x, y, width) + 1
    return x + 10


def draw_hand(game: Round, seat: int, extra: int | None = None) -> bytes:
    """只給本人看的手牌，剛摸到的牌放在最右邊。extra 是胡別人的牌。"""
    width, small, margin = 58, 40, 12
    hand, last = list(game.hands[seat]), extra
    if extra is None and game.drawn is not None and game.turn == seat:
        last = game.drawn
        hand.remove(last)
    tall = width * H // W
    shown = bool(game.melds[seat] or game.flowers[seat])
    size = (margin * 2 + 18 * (width + 2) + 16, margin * 2 + tall + (small * H // W + 10 if shown else 0))
    image = Image.new("RGB", size, TABLE)
    x = margin
    for tile in sorted(hand):
        x += paste(image, kind(tile), x, margin, width) + 2
    if last is not None:
        paste(image, kind(last), x + 16, margin, width)
    x, y = margin, margin + tall + 10
    for meld in game.melds[seat]:
        x = draw_meld(image, meld, x, y, small)
    for tile in game.flowers[seat]:
        x += paste(image, kind(tile), x, y, small) + 1
    return to_png(image)


def draw_table(game: Round) -> bytes:
    """所有人都看得到的牌桌。一局結束後會公開贏家與聽牌者的手牌。"""
    width, per_row, left = 36, 22, 62
    tall = width * H // W
    row = tall + 6
    opened = set()
    if game.result:
        opened = {w.seat for w in game.result.wins} | set(game.result.tenpai)
    strips = []
    for i in range(4):
        seat = (game.dealer + i) % 4
        lines = max(1, -(-len(game.rivers[seat]) // per_row))
        strips.append((seat, (lines + bool(game.melds[seat] or game.flowers[seat]) + (seat in opened)) * row + 12))
    header = tall + 24
    image = Image.new("RGB", (left + per_row * (width + 2) + 28, header + sum(h + 6 for _, h in strips)), TABLE)
    d = ImageDraw.Draw(image)
    x, middle = 14, header // 2
    if indicators := getattr(game, "indicators", None):
        label = "寶牌指示牌"
        d.text((x, middle), label, font=font("board.otf", 22), fill="white", anchor="lm")
        x += 126
        for i, tile in enumerate(indicators):
            x += paste(image, kind(tile) if i < game.shown else None, x, 12, width) + 2
        if game.result and any(game.riichi[w.seat] for w in game.result.wins):
            d.text((x + 12, middle), "裡寶牌", font=font("board.otf", 22), fill="white", anchor="lm")
            x += 92
            for tile in game.hidden[: game.shown]:
                x += paste(image, kind(tile), x, 12, width) + 2
    d.text((image.width - 14, middle), f"剩餘 {game.live()} 張", font=font("board.otf", 22), fill="white", anchor="rm")
    y = header
    for seat, height in strips:
        active = not game.result and not game.offered and game.turn == seat
        d.rounded_rectangle((6, y, image.width - 7, y + height), 8, fill=ACTIVE if active else "#185a39")
        d.text((34, y + height / 2), WINDS[game.wind(seat)], font=font("board.otf", 34), fill="#ffd54f" if seat == game.dealer else "white", anchor="mm")
        top = y + 8
        if seat in opened:
            x = left
            for tile in sorted(game.hands[seat]):
                x += paste(image, kind(tile), x, top, width) + 1
            win = next((w for w in game.result.wins if w.seat == seat), None)
            if win and win.source is not None:
                paste(image, kind(win.tile), x + 10, top, width)
            top += row
        if game.melds[seat] or game.flowers[seat]:
            x = left
            for meld in game.melds[seat]:
                x = draw_meld(image, meld, x, top, width)
            for tile in game.flowers[seat]:
                x += paste(image, kind(tile), x, top, width) + 1
            top += row
        x = left
        for i, item in enumerate(game.rivers[seat]):
            if i and i % per_row == 0:
                x, top = left, top + row
            before = x
            x += paste(image, kind(item.tile), x, top, width, item.riichi) + 1
            if item.called:  # 已被拿走的牌變暗
                shade = Image.new("RGBA", (x - before - 1, tall), (24, 90, 57, 150))
                image.paste(shade, (before, top), shade)
            elif game.offered == (seat, item.tile):
                d.rounded_rectangle((before - 1, top - 1, x - 1, top + tall), 5, outline="#ffd54f", width=3)
        y += height + 6
    return to_png(image)
