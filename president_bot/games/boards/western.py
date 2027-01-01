import re

import chess
from PIL import Image, ImageDraw

from .base import BoardGame, font

CELL, EDGE = 60, 28


class WesternChess(BoardGame):
    name = "西洋棋"
    sides = ("白方", "黑方")
    hint = "例如 e2e4、Nf3、O-O；升變可寫 e7e8n"

    def __init__(self, fen: str = chess.STARTING_FEN):
        super().__init__()
        self.board = chess.Board(fen)
        self.turn = 0 if self.board.turn == chess.WHITE else 1

    def _parse(self, text: str) -> chess.Move:
        text = text.strip()
        plain = text.replace(" ", "").replace("-", "").lower()
        if re.fullmatch(r"[a-h][1-8][a-h][1-8][qrbn]?", plain):
            move = chess.Move.from_uci(plain)
            if move not in self.board.legal_moves and len(plain) == 4:
                move = chess.Move.from_uci(plain + "q")  # 沒指定時升變為后
            if move in self.board.legal_moves:
                return move
            raise ValueError("這步不合法。" + ("你正被將軍。" if self.board.is_check() else ""))
        try:
            return self.board.parse_san(text.replace("0", "O"))
        except ValueError:
            raise ValueError(f"看不懂或不合法的走法。{self.hint}") from None

    def play(self, text: str) -> None:
        self.board.push(self._parse(text))
        self.turn = 1 - self.turn
        b = self.board
        if b.is_checkmate():
            self.result = (1 - self.turn, "將死")
        elif b.is_stalemate():
            self.result = (None, "逼和")
        elif b.is_insufficient_material():
            self.result = (None, "雙方子力不足以將死")
        elif b.is_repetition(3):
            self.result = (None, "同一局面出現三次")
        elif b.halfmove_clock >= 100:
            self.result = (None, "連續 50 回合沒有吃子或動兵")

    def status(self) -> str:
        return "將軍！" if self.board.is_check() else ""

    def draw(self) -> Image.Image:
        size = CELL * 8 + EDGE * 2
        image = Image.new("RGB", (size, size), "#3b2a1e")
        d = ImageDraw.Draw(image)
        last = {self.board.peek().from_square, self.board.peek().to_square} if self.board.move_stack else set()
        for square in chess.SQUARES:
            col, row = chess.square_file(square), 7 - chess.square_rank(square)
            x, y = EDGE + col * CELL, EDGE + row * CELL
            light = (col + row) % 2 == 0
            color = ("#f6e27a" if light else "#d9bd3f") if square in last else ("#f0d9b5" if light else "#b58863")
            d.rectangle((x, y, x + CELL - 1, y + CELL - 1), fill=color)
            piece = self.board.piece_at(square)
            if piece:
                # 都用實心字形，再以顏色與外框區分黑白
                glyph = chess.UNICODE_PIECE_SYMBOLS[piece.symbol().lower()]
                fill, stroke = ("white", "black") if piece.color else ("#1c1c1c", "#d0d0d0")
                d.text(
                    (x + CELL / 2, y + CELL / 2), glyph, font=font("chess.ttf", 48), fill=fill, anchor="mm",
                    stroke_width=2 if piece.color else 1, stroke_fill=stroke,
                )
        for i in range(8):
            at = EDGE + i * CELL + CELL / 2
            for edge in (EDGE / 2, size - EDGE / 2):
                d.text((at, edge), "abcdefgh"[i], font=font("board.otf", 16), fill="white", anchor="mm")
                d.text((edge, at), str(8 - i), font=font("board.otf", 16), fill="white", anchor="mm")
        return image
