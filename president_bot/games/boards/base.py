import io
from functools import lru_cache
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

ASSETS = Path(__file__).parents[2] / "assets"


@lru_cache
def font(name: str, size: int) -> ImageFont.FreeTypeFont:
    return ImageFont.truetype(str(ASSETS / name), size)


class BoardGame:
    name = ""
    sides = ("", "")  # 先手、後手的名稱
    move_seconds = 180
    hint = ""  # 走法的輸入範例

    def __init__(self):
        self.turn = 0  # 0 為先手
        self.result: tuple[int | None, str] | None = None  # (贏家, 原因)，贏家為 None 代表和棋

    def side(self, player: int) -> str:
        return self.sides[player]

    def play(self, text: str) -> None:
        """走一步。不合法時丟出含原因的 ValueError，且不改變局面。"""
        raise NotImplementedError

    def status(self) -> str:
        return ""

    def draw(self) -> Image.Image:
        raise NotImplementedError

    def render(self) -> bytes:
        buffer = io.BytesIO()
        self.draw().save(buffer, "PNG")
        return buffer.getvalue()


def disc(draw: ImageDraw.ImageDraw, x: float, y: float, r: float, text: str, color: str, fill="#f5deb3") -> None:
    """畫一枚刻字的圓形棋子。"""
    draw.ellipse((x - r, y - r, x + r, y + r), fill=fill, outline="#5b3a1e", width=3)
    if text:
        draw.ellipse((x - r + 5, y - r + 5, x + r - 5, y + r - 5), outline=color, width=2)
        draw.text((x, y), text, font=font("board.otf", int(r * 1.15)), fill=color, anchor="mm")
