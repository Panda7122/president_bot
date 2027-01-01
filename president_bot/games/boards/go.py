import re

from PIL import Image, ImageDraw

from .base import BoardGame, font

LETTERS = "ABCDEFGHJKLMNOPQRST"  # 依慣例跳過 I
KOMI = 7.5
STARS = {9: (2, 4, 6), 13: (3, 6, 9), 19: (3, 9, 15)}
Pos = tuple[int, int]


class Go(BoardGame):
    name = "圍棋"
    sides = ("黑方", "白方")
    hint = "輸入交叉點座標，例如 D4"

    def __init__(self, size: int = 19):
        super().__init__()
        self.size = size
        self.stones: dict[Pos, int] = {}
        self.ko: Pos | None = None
        self.last: Pos | None = None
        self.passes = 0
        self.captured = [0, 0]
        self.dead: set[Pos] = set()

    @property
    def scoring(self) -> bool:
        """雙方連續虛手後，進入確認死子的階段。"""
        return self.passes >= 2 and self.result is None

    def point(self, text: str) -> Pos:
        match = re.fullmatch(r"([A-HJ-T])(\d{1,2})", text.strip().upper().replace(" ", ""))
        if match:
            pos = LETTERS.index(match[1]), int(match[2]) - 1
            if pos[0] < self.size and 0 <= pos[1] < self.size:
                return pos
        raise ValueError(f"座標必須在 A1 到 {LETTERS[self.size - 1]}{self.size} 之間（沒有 I）。")

    def around(self, pos: Pos) -> list[Pos]:
        x, y = pos
        return [(a, b) for a, b in ((x + 1, y), (x - 1, y), (x, y + 1), (x, y - 1)) if 0 <= a < self.size and 0 <= b < self.size]

    def group(self, stones: dict[Pos, int], start: Pos) -> tuple[set[Pos], set[Pos]]:
        """回傳 (相連的同色棋子或空點, 相鄰的其他點)。"""
        color, seen, border, todo = stones.get(start), {start}, set(), [start]
        while todo:
            for near in self.around(todo.pop()):
                if stones.get(near) != color:
                    border.add(near)
                elif near not in seen:
                    seen.add(near)
                    todo.append(near)
        return seen, border

    def play(self, text: str) -> None:
        pos = self.point(text)
        if pos in self.stones:
            raise ValueError("這裡已經有棋子了。")
        if pos == self.ko:
            raise ValueError("打劫，不能立即提回。")
        stones = {**self.stones, pos: self.turn}
        taken: set[Pos] = set()
        for near in self.around(pos):
            if stones.get(near) == 1 - self.turn and near not in taken:
                group, border = self.group(stones, near)
                if all(p in stones for p in border):
                    taken |= group
        for p in taken:
            del stones[p]
        group, border = self.group(stones, pos)
        free = [p for p in border if p not in stones]
        if not free:
            raise ValueError("禁止自殺，這裡沒有氣。")
        # 只提一子，且自己也是只有一口氣的單子，才會形成打劫
        self.ko = next(iter(taken)) if len(taken) == 1 and len(group) == 1 and len(free) == 1 else None
        self.stones, self.last, self.passes = stones, pos, 0
        self.captured[self.turn] += len(taken)
        self.turn = 1 - self.turn

    def pass_turn(self) -> None:
        self.passes += 1
        self.ko = self.last = None
        self.turn = 1 - self.turn

    def toggle_dead(self, text: str) -> None:
        """標記或取消一整塊相連的死子。"""
        pos = self.point(text)
        if pos not in self.stones:
            raise ValueError("這裡沒有棋子。")
        group, _ = self.group(self.stones, pos)
        self.dead = self.dead - group if pos in self.dead else self.dead | group

    def resume(self) -> None:
        self.passes = 0
        self.dead.clear()

    def score(self) -> tuple[float, float]:
        """數子規則：棋子加上圍住的空點，白方再加貼目。"""
        stones = {p: c for p, c in self.stones.items() if p not in self.dead}
        points = [0.0, KOMI]
        for color in stones.values():
            points[color] += 1
        seen: set[Pos] = set()
        for x in range(self.size):
            for y in range(self.size):
                if (x, y) in stones or (x, y) in seen:
                    continue
                area, border = self.group(stones, (x, y))
                seen |= area
                owners = {stones[p] for p in border}
                if len(owners) == 1:
                    points[owners.pop()] += len(area)
        return points[0], points[1]

    def finish(self) -> None:
        black, white = self.score()
        self.result = (0 if black > white else 1, f"黑 {black:g} 比白 {white:g}（含貼目 {KOMI}）")

    def status(self) -> str:
        if self.scoring:
            black, white = self.score()
            return f"雙方虛手，請標記死子並確認\n目前計算：黑 {black:g}，白 {white:g}（含貼目 {KOMI}）"
        text = f"提子：黑 {self.captured[0]}，白 {self.captured[1]}"
        return f"對方虛手。{text}" if self.passes else text

    def draw(self) -> Image.Image:
        cell = {9: 54, 13: 42, 19: 34}[self.size]
        edge = 40
        total = edge * 2 + cell * (self.size - 1)
        image = Image.new("RGB", (total, total), "#dcb35c")
        d = ImageDraw.Draw(image)

        def at(pos: Pos) -> tuple[int, int]:
            return edge + pos[0] * cell, total - edge - pos[1] * cell

        for i in range(self.size):
            d.line((*at((i, 0)), *at((i, self.size - 1))), fill="#3b2a1e", width=2)
            d.line((*at((0, i)), *at((self.size - 1, i))), fill="#3b2a1e", width=2)
            x, y = at((i, i))
            for side in (12, total - 12):
                d.text((x, side), LETTERS[i], font=font("board.otf", 15), fill="#3b2a1e", anchor="mm")
                d.text((side, y), str(i + 1), font=font("board.otf", 15), fill="#3b2a1e", anchor="mm")
        for a in STARS[self.size]:
            for b in STARS[self.size]:
                x, y = at((a, b))
                d.ellipse((x - 4, y - 4, x + 4, y + 4), fill="#3b2a1e")
        r = cell * 0.46
        for pos, color in self.stones.items():
            x, y = at(pos)
            d.ellipse((x - r, y - r, x + r, y + r), fill="white" if color else "#1c1c1c", outline="#1c1c1c", width=1)
            if pos in self.dead:
                s = r * 0.5
                d.line((x - s, y - s, x + s, y + s), fill="#e74c3c", width=4)
                d.line((x - s, y + s, x + s, y - s), fill="#e74c3c", width=4)
            elif pos == self.last:
                d.ellipse((x - 5, y - 5, x + 5, y + 5), fill="#e74c3c")
        return image
