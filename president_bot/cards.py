"""抽卡、圖鑑、分解與交換。"""

import io
import logging
from functools import lru_cache

from PIL import Image, ImageDraw, ImageOps

from .catalog import Card, Catalog
from .games.boards.base import font
from .games.casino import rng
from .wallet import UserError, Wallet

log = logging.getLogger(__name__)
SCHEMA = """
CREATE TABLE IF NOT EXISTS cards (
    guild_id INTEGER NOT NULL, user_id INTEGER NOT NULL, card TEXT NOT NULL,
    count INTEGER NOT NULL CHECK (count > 0),
    PRIMARY KEY (guild_id, user_id, card)
);
"""
WIDTH, HEIGHT, EDGE, GAP = 150, 200, 7, 10


class CardError(UserError):
    pass


class Cards:
    def __init__(self, wallet: Wallet, catalog: Catalog):
        self.wallet, self.db, self.catalog = wallet, wallet.db, catalog
        self.db.executescript(SCHEMA)
        # 沒有卡牌的稀有度不參與抽卡
        self.pool = {
            r: cards for r in catalog.rarities.values() if r.weight and (cards := [c for c in catalog.cards.values() if c.rarity == r])
        }

    def find(self, text: str) -> Card:
        """依名稱或 id 尋找。"""
        text = text.strip()
        card = self.catalog.cards.get(text) or next((c for c in self.catalog.cards.values() if c.name == text), None)
        if card is None:
            raise CardError("沒有這張卡牌，請從選單中選擇。")
        return card

    def chances(self) -> list[tuple[str, float]]:
        total = sum(r.weight for r in self.pool)
        return [(f"{r.emoji} {r.name}", r.weight / total) for r in self.pool]

    def owned(self, guild: int, user: int) -> dict[str, int]:
        """擁有的張數，不含已經從清單移除的卡牌。"""
        rows = self.db.execute("SELECT card, count FROM cards WHERE guild_id = ? AND user_id = ?", (guild, user))
        return {card: n for card, n in rows if card in self.catalog.cards}

    def _add(self, guild: int, user: int, card: str) -> None:
        self.db.execute(
            "INSERT INTO cards VALUES (?, ?, ?, 1) ON CONFLICT DO UPDATE SET count = count + 1", (guild, user, card)
        )

    def _take(self, guild: int, user: int, card: str, n: int) -> None:
        where = (guild, user, card)
        if not self.db.execute(
            "DELETE FROM cards WHERE guild_id = ? AND user_id = ? AND card = ? AND count = ?", (*where, n)
        ).rowcount:
            self.db.execute("UPDATE cards SET count = count - ? WHERE guild_id = ? AND user_id = ? AND card = ?", (n, *where))

    def draw(self, guild: int, user: int, n: int) -> list[tuple[Card, bool]]:
        """抽 n 張，回傳 (卡牌, 是否第一次擁有)。"""
        rarities = list(self.pool)
        picked = [rng.choice(self.pool[r]) for r in rng.choices(rarities, [r.weight for r in rarities], k=n)]
        seen, result = set(self.owned(guild, user)), []
        with self.db:
            self.wallet._change(guild, user, -self.catalog.draw_price * n, "抽卡")
            for card in picked:
                self._add(guild, user, card.id)
                result.append((card, card.id not in seen))
                seen.add(card.id)
        return result

    def pick(self) -> Card:
        """隨機一張，機率與抽卡相同。"""
        return rng.choice(self.pool[rng.choices(list(self.pool), [r.weight for r in self.pool])[0]])

    def give(self, guild: int, user: int, card: Card) -> bool:
        """免費得到一張，回傳是否第一次擁有。"""
        new = card.id not in self.owned(guild, user)
        with self.db:
            self._add(guild, user, card.id)
        return new

    def recycle(self, guild: int, user: int, card: Card | None) -> tuple[int, int]:
        """分解重複的卡牌，每種保留一張。card 為 None 時分解全部。回傳 (張數, 金額)。"""
        owned = self.owned(guild, user)
        extra = {c: n - 1 for c, n in owned.items() if n > 1 and (card is None or c == card.id)}
        if not extra:
            raise CardError("沒有重複的卡牌可以分解。" if card is None else f"「{card.name}」沒有重複的可以分解。")
        money = sum(self.catalog.cards[c].rarity.refund * n for c, n in extra.items())
        with self.db:
            for c, n in extra.items():
                self._take(guild, user, c, n)
            if money:
                self.wallet._change(guild, user, money, "分解卡牌")
        return sum(extra.values()), money

    def check_trade(self, guild: int, a: int, mine: Card, b: int, theirs: Card) -> None:
        if mine == theirs:
            raise CardError("兩張卡牌是一樣的。")
        for user, card in ((a, mine), (b, theirs)):
            if not self.owned(guild, user).get(card.id):
                raise CardError(f"<@{user}> 沒有「{card.name}」。")

    def trade(self, guild: int, a: int, mine: Card, b: int, theirs: Card) -> None:
        self.check_trade(guild, a, mine, b, theirs)
        with self.db:
            for giver, taker, card in ((a, b, mine), (b, a, theirs)):
                self._take(guild, giver, card.id, 1)
                self._add(guild, taker, card.id)


@lru_cache(256)
def thumbnail(card: Card) -> Image.Image:
    image = Image.new("RGB", (WIDTH, HEIGHT), card.rarity.color)
    inner = (WIDTH - 2 * EDGE, HEIGHT - 2 * EDGE)
    try:
        if card.image:
            with Image.open(card.image) as source:
                picture = ImageOps.fit(source.convert("RGBA"), inner, Image.LANCZOS)
            image.paste("#2b2d31", (EDGE, EDGE, WIDTH - EDGE, HEIGHT - EDGE))
            image.paste(picture, (EDGE, EDGE), picture)
            return image
    except (OSError, ValueError, Image.DecompressionBombError) as error:
        log.warning("無法讀取卡牌圖片 %s：%s", card.image, error)
    d = ImageDraw.Draw(image)
    d.rectangle((EDGE, EDGE, WIDTH - EDGE - 1, HEIGHT - EDGE - 1), fill="#2b2d31")
    d.text((WIDTH / 2, HEIGHT / 2), card.rarity.name, font=font("board.otf", 40), fill=card.rarity.color, anchor="mm")
    return image


def draw_sheet(cards: list[Card]) -> bytes:
    """把抽到的卡牌排成一張圖，每列 5 張。"""
    columns, rows = min(5, len(cards)), -(-len(cards) // 5)
    sheet = Image.new("RGB", (columns * (WIDTH + GAP) + GAP, rows * (HEIGHT + GAP) + GAP), "#1e1f22")
    for i, card in enumerate(cards):
        sheet.paste(thumbnail(card), (GAP + i % 5 * (WIDTH + GAP), GAP + i // 5 * (HEIGHT + GAP)))
    buffer = io.BytesIO()
    sheet.save(buffer, "PNG")
    return buffer.getvalue()
