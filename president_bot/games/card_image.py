"""撲克牌圖片。"""

import io

from PIL import Image, ImageDraw

from .boards.base import font
from .casino import Card

WIDTH, HEIGHT, GAP = 76, 108, 8
TABLE = "#1e6b45"


def _card(card: Card | None) -> Image.Image:
    """card 為 None 時畫牌背。"""
    image = Image.new("RGB", (WIDTH, HEIGHT), TABLE)
    d = ImageDraw.Draw(image)
    box = (0, 0, WIDTH - 1, HEIGHT - 1)
    if card is None:
        d.rounded_rectangle(box, 9, fill="#22409a", outline="white", width=4)
        for i in range(14, WIDTH - 12, 12):
            for j in range(14, HEIGHT - 12, 12):
                d.ellipse((i, j, i + 5, j + 5), fill="#8ea6ee")
        return image
    rank, suit = card
    color = "#c62828" if suit in "♥♦" else "#1c1c1c"
    d.rounded_rectangle(box, 9, fill="white", outline="#9a9a9a", width=1)
    d.text((8, 4), rank, font=font("board.otf", 25), fill=color, anchor="la")
    d.text((WIDTH - 9, HEIGHT - 8), suit, font=font("chess.ttf", 24), fill=color, anchor="rs")
    d.text((WIDTH / 2, HEIGHT / 2 + 8), suit, font=font("chess.ttf", 46), fill=color, anchor="mm")
    return image


def draw_rows(rows: list[tuple[str, list[Card | None]]], per_row: int = 7) -> bytes:
    """每列為 (標題, 牌)。牌太多會自動換行；標題只能用內建字型有的字。"""
    lines: list[tuple[str, list[Card | None]]] = []
    for label, cards in rows:
        for i in range(0, max(1, len(cards)), per_row):
            lines.append((label if i == 0 else "", cards[i : i + per_row]))
    margin = 14
    heights = [HEIGHT + GAP + (30 if label else 0) for label, _ in lines]
    columns = max(3, *(len(cards) for _, cards in lines))
    image = Image.new("RGB", (margin * 2 + columns * (WIDTH + GAP) - GAP, margin * 2 + sum(heights) - GAP), TABLE)
    d, y = ImageDraw.Draw(image), margin
    for (label, cards), height in zip(lines, heights):
        top = y
        if label:
            d.text((margin, y), label, font=font("board.otf", 21), fill="white", anchor="la")
            top += 30
        for i, card in enumerate(cards):
            image.paste(_card(card), (margin + i * (WIDTH + GAP), top))
        y += height
    buffer = io.BytesIO()
    image.save(buffer, "PNG")
    return buffer.getvalue()
