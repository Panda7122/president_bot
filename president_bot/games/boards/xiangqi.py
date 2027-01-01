import re

from PIL import Image, ImageDraw

from .base import BoardGame, disc, font

COLS, ROWS = 9, 10
CELL, EDGE = 54, 46
# 大寫為紅方、小寫為黑方：帥仕相馬車炮兵
NAMES = dict(zip("KAEHRCPkaehrcp", "帥仕相傌俥炮兵將士象馬車包卒"))
START = "rheakaehr/9/1c5c1/p1p1p1p1p/9/9/P1P1P1P1P/1C5C1/9/RHEAKAEHR"
Pos = tuple[int, int]  # (行 0–8, 列 0–9)，列 0 為紅方底線


def parse_board(text: str) -> dict[Pos, str]:
    board = {}
    for i, line in enumerate(text.split("/")):
        col = 0
        for ch in line:
            if ch.isdigit():
                col += int(ch)
            else:
                board[col, ROWS - 1 - i] = ch
                col += 1
    return board


def red(piece: str) -> bool:
    return piece.isupper()


def in_palace(pos: Pos, is_red: bool) -> bool:
    return 3 <= pos[0] <= 5 and (pos[1] <= 2 if is_red else pos[1] >= 7)


def between(board: dict[Pos, str], a: Pos, b: Pos) -> int | None:
    """同一直線上兩點之間的棋子數，不在同一直線則為 None。"""
    if a == b or (a[0] != b[0] and a[1] != b[1]):
        return None
    dx, dy = (b[0] > a[0]) - (b[0] < a[0]), (b[1] > a[1]) - (b[1] < a[1])
    n, x, y = 0, a[0] + dx, a[1] + dy
    while (x, y) != b:
        n += (x, y) in board
        x, y = x + dx, y + dy
    return n


def reaches(board: dict[Pos, str], a: Pos, b: Pos) -> bool:
    """棋子走法是否到得了，不考慮走完後會不會被將軍。"""
    piece, target = board[a], board.get(b)
    if target and red(target) == red(piece):
        return False
    is_red, kind = red(piece), piece.lower()
    dx, dy = b[0] - a[0], b[1] - a[1]
    if kind == "k":
        if target and target.lower() == "k":
            return dx == 0 and between(board, a, b) == 0  # 將帥照面
        return abs(dx) + abs(dy) == 1 and in_palace(b, is_red)
    if kind == "a":
        return abs(dx) == abs(dy) == 1 and in_palace(b, is_red)
    if kind == "e":
        own_side = b[1] <= 4 if is_red else b[1] >= 5
        return abs(dx) == abs(dy) == 2 and own_side and (a[0] + dx // 2, a[1] + dy // 2) not in board
    if kind == "h":
        if sorted((abs(dx), abs(dy))) != [1, 2]:
            return False
        leg = (a[0] + dx // 2, a[1]) if abs(dx) == 2 else (a[0], a[1] + dy // 2)
        return leg not in board
    if kind == "r":
        return between(board, a, b) == 0
    if kind == "c":
        return between(board, a, b) == (1 if target else 0)
    forward = 1 if is_red else -1
    crossed = a[1] >= 5 if is_red else a[1] <= 4
    return (dx, dy) == (0, forward) or (crossed and abs(dx) == 1 and dy == 0)


def in_check(board: dict[Pos, str], is_red: bool) -> bool:
    king = next(pos for pos, p in board.items() if p == ("K" if is_red else "k"))
    return any(red(p) != is_red and reaches(board, pos, king) for pos, p in board.items())


def after(board: dict[Pos, str], a: Pos, b: Pos) -> dict[Pos, str]:
    new = dict(board)
    new[b] = new.pop(a)
    return new


def legal(board: dict[Pos, str], a: Pos, b: Pos) -> bool:
    return reaches(board, a, b) and not in_check(after(board, a, b), red(board[a]))


def has_move(board: dict[Pos, str], is_red: bool) -> bool:
    return any(
        red(p) == is_red and legal(board, pos, (x, y))
        for pos, p in board.items() for x in range(COLS) for y in range(ROWS)
    )


class Xiangqi(BoardGame):
    name = "象棋"
    sides = ("紅方", "黑方")
    hint = "輸入起點與終點的座標，例如 b3e3"

    def __init__(self, layout: str = START, turn: int = 0):
        super().__init__()
        self.board = parse_board(layout)
        self.turn = turn
        self.last: tuple[Pos, ...] = ()
        # 每一步之後的 (局面, 走的人, 是否將軍)，用來判斷重複與長將
        self.history: list[tuple[object, int | None, bool]] = [(self._key(), None, False)]

    def _key(self):
        return frozenset(self.board.items()), self.turn

    def play(self, text: str) -> None:
        match = re.fullmatch(r"([a-i])(10|[1-9])([a-i])(10|[1-9])", re.sub(r"[\s\-,]", "", text.lower()))
        if not match:
            raise ValueError("格式錯誤，請輸入起點與終點的座標，例如 b3e3。")
        c1, r1, c2, r2 = match.groups()
        a, b = ("abcdefghi".index(c1), int(r1) - 1), ("abcdefghi".index(c2), int(r2) - 1)
        piece, is_red = self.board.get(a), self.turn == 0
        if piece is None or red(piece) != is_red:
            raise ValueError("起點沒有你的棋子。")
        if not reaches(self.board, a, b):
            raise ValueError(f"{NAMES[piece]}不能這樣走。")
        if not legal(self.board, a, b):
            raise ValueError("這樣走會讓自己被將軍。")
        self.board, self.last = after(self.board, a, b), (a, b)
        mover, self.turn = self.turn, 1 - self.turn
        self.history.append((self._key(), mover, in_check(self.board, not is_red)))
        if not has_move(self.board, not is_red):
            self.result = (mover, "將死" if self.history[-1][2] else "困斃，對方無子可動")
        else:
            self._check_repetition()

    def _check_repetition(self) -> None:
        """同一局面出現三次：單方長將判負，否則和棋。"""
        seen = [i for i, (key, *_) in enumerate(self.history) if key == self.history[-1][0]]
        if len(seen) < 3:
            return
        cycle = self.history[seen[0] + 1 :]
        always = [all(check for _, mover, check in cycle if mover == side) for side in (0, 1)]
        if always[0] != always[1]:
            loser = 0 if always[0] else 1
            self.result = (1 - loser, f"{self.sides[loser]}長將")
        else:
            self.result = (None, "同一局面出現三次")

    def status(self) -> str:
        return "將軍！" if self.history[-1][2] else ""

    def draw(self) -> Image.Image:
        width, height = EDGE * 2 + CELL * 8, EDGE * 2 + CELL * 9
        image = Image.new("RGB", (width, height), "#e3b778")
        d = ImageDraw.Draw(image)

        def at(col: float, row: float) -> tuple[float, float]:
            return EDGE + col * CELL, height - EDGE - row * CELL

        for row in range(ROWS):
            d.line((*at(0, row), *at(8, row)), fill="#5b3a1e", width=2)
        for col in range(COLS):
            for low, high in ((0, 4), (5, 9)) if 0 < col < 8 else ((0, 9),):
                d.line((*at(col, low), *at(col, high)), fill="#5b3a1e", width=2)
        for low in (0, 7):
            d.line((*at(3, low), *at(5, low + 2)), fill="#5b3a1e", width=2)
            d.line((*at(5, low), *at(3, low + 2)), fill="#5b3a1e", width=2)
        d.text(at(2, 4.5), "楚 河", font=font("board.otf", 26), fill="#8a5a2b", anchor="mm")
        d.text(at(6, 4.5), "漢 界", font=font("board.otf", 26), fill="#8a5a2b", anchor="mm")
        for pos, piece in self.board.items():
            fill = "#fff2a8" if pos in self.last else "#f5deb3"
            disc(d, *at(*pos), CELL * 0.45, NAMES[piece], "#b71c1c" if red(piece) else "#1c1c1c", fill)
        if self.last and self.last[0] not in self.board:
            x, y = at(*self.last[0])
            d.ellipse((x - 7, y - 7, x + 7, y + 7), fill="#c0392b")
        for col in range(COLS):
            d.text((at(col, 0)[0], height - 11), "abcdefghi"[col], font=font("board.otf", 15), fill="#3b2a1e", anchor="mm")
        for row in range(ROWS):
            d.text((10, at(0, row)[1]), str(row + 1), font=font("board.otf", 15), fill="#3b2a1e", anchor="mm")
        return image
