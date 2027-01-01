import re

from PIL import Image, ImageDraw

from ..casino import rng
from .base import BoardGame, disc, font

COLS, ROWS = 8, 4
CELL, EDGE = 70, 34
RED_NAMES, BLACK_NAMES = "帥仕相俥傌炮兵", "將士象車馬包卒"
COUNTS = (1, 2, 2, 2, 2, 2, 5)
GENERAL, CANNON, SOLDIER = 0, 5, 6
DRAW_AFTER = 50
Pos = tuple[int, int]
Piece = tuple[int, int]  # (顏色 0 紅 1 黑, 階級 0 最大)


def outranks(attacker: int, target: int) -> bool:
    """包（炮）以外的棋子能否吃掉對方。"""
    if attacker == SOLDIER and target == GENERAL:
        return True
    if attacker == GENERAL and target == SOLDIER:
        return False
    return attacker <= target


class Banqi(BoardGame):
    name = "暗棋"
    sides = ("先手", "後手")
    move_seconds = 60
    hint = "翻棋輸入一個座標，例如 a1；移動或吃子輸入起點與終點，例如 a1a2"

    def __init__(self, pieces: list[Piece] | None = None):
        """pieces 為由左下開始逐列排列的棋子，只供測試指定牌局。"""
        super().__init__()
        if pieces is None:
            pieces = [(color, rank) for color in (0, 1) for rank, n in enumerate(COUNTS) for _ in range(n)]
            rng.shuffle(pieces)
        self.board: dict[Pos, Piece] = {(i % COLS, i // COLS): p for i, p in enumerate(pieces)}
        self.hidden: set[Pos] = set(self.board)
        self.first_color: int | None = None
        self.last: tuple[Pos, ...] = ()
        self.quiet = 0

    def color(self, player: int) -> int | None:
        return None if self.first_color is None else self.first_color ^ player

    def side(self, player: int) -> str:
        color = self.color(player)
        return self.sides[player] if color is None else ("黑方" if color else "紅方")

    def reaches(self, a: Pos, b: Pos) -> bool:
        color, rank = self.board[a]
        distance = abs(a[0] - b[0]) + abs(a[1] - b[1])
        target = self.board.get(b)
        if target is None:
            return distance == 1
        if b in self.hidden or target[0] == color:
            return False
        if rank == CANNON:
            if a[0] != b[0] and a[1] != b[1]:
                return False
            dx, dy = (b[0] > a[0]) - (b[0] < a[0]), (b[1] > a[1]) - (b[1] < a[1])
            return sum((a[0] + dx * i, a[1] + dy * i) in self.board for i in range(1, distance)) == 1
        return distance == 1 and outranks(rank, target[1])

    def can_act(self, player: int) -> bool:
        color = self.color(player)
        return bool(self.hidden) or any(
            piece[0] == color and self.reaches(pos, (x, y))
            for pos, piece in self.board.items() for x in range(COLS) for y in range(ROWS)
        )

    def play(self, text: str) -> None:
        cells = re.findall(r"([a-h])([1-4])", text.lower())
        if not cells or len(cells) > 2 or len(re.sub(r"[\s\-,]", "", text)) != len(cells) * 2:
            raise ValueError(f"格式錯誤。{self.hint}")
        places = [("abcdefgh".index(c), int(r) - 1) for c, r in cells]
        if len(places) == 1:
            if places[0] not in self.hidden:
                raise ValueError("這裡沒有蓋著的棋子。")
            self.hidden.remove(places[0])
            if self.first_color is None:
                self.first_color = self.board[places[0]][0]
            self.quiet = 0
        else:
            a, b = places
            if a in self.hidden:
                raise ValueError("這枚棋子還沒翻開。")
            if a not in self.board or self.board[a][0] != self.color(self.turn):
                raise ValueError("起點沒有你的棋子。")
            if not self.reaches(a, b):
                raise ValueError("不能這樣走，或吃不了這枚棋子。")
            self.quiet = 0 if b in self.board else self.quiet + 1
            self.board[b] = self.board.pop(a)
        self.last = tuple(places)
        mover, self.turn = self.turn, 1 - self.turn
        enemy = self.color(self.turn)
        if not any(color == enemy for color, _ in self.board.values()):
            self.result = (mover, "吃光對方所有棋子")
        elif not self.can_act(self.turn):
            self.result = (mover, "對方無法行動")
        elif self.quiet >= DRAW_AFTER:
            self.result = (None, f"連續 {DRAW_AFTER} 步沒有翻棋或吃子")

    def status(self) -> str:
        return f"已連續 {self.quiet} 步沒有翻棋或吃子" if self.quiet >= 30 else ""

    def draw(self) -> Image.Image:
        width, height = EDGE * 2 + CELL * COLS, EDGE * 2 + CELL * ROWS
        image = Image.new("RGB", (width, height), "#e3b778")
        d = ImageDraw.Draw(image)
        for x in range(COLS):
            for y in range(ROWS):
                left, top = EDGE + x * CELL, height - EDGE - (y + 1) * CELL
                fill = "#f3d27a" if (x, y) in self.last else "#e3b778"
                d.rectangle((left, top, left + CELL, top + CELL), fill=fill, outline="#5b3a1e", width=2)
                if (x, y) not in self.board:
                    continue
                color, rank = self.board[x, y]
                middle = left + CELL / 2, top + CELL / 2
                if (x, y) in self.hidden:
                    disc(d, *middle, CELL * 0.42, "", "", "#a9713b")
                else:
                    names = BLACK_NAMES if color else RED_NAMES
                    disc(d, *middle, CELL * 0.42, names[rank], "#1c1c1c" if color else "#b71c1c")
        for x in range(COLS):
            for y in (EDGE / 2, height - EDGE / 2):
                d.text((EDGE + (x + 0.5) * CELL, y), "abcdefgh"[x], font=font("board.otf", 17), fill="#3b2a1e", anchor="mm")
        for y in range(ROWS):
            for x in (EDGE / 2, width - EDGE / 2):
                d.text((x, height - EDGE - (y + 0.5) * CELL), str(y + 1), font=font("board.otf", 17), fill="#3b2a1e", anchor="mm")
        return image
