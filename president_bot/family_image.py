"""家譜圖：往上、往下各兩代，配偶並排。"""

import io
import logging
import unicodedata
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont, ImageOps

from .family import Ties

log = logging.getLogger(__name__)
# 成員名稱什麼字都有，字型太大不適合放進專案，所以使用系統的。(路徑, ttc 裡的編號)
FONTS = (
    ("/usr/share/fonts/noto-cjk/NotoSansCJK-Regular.ttc", 3), ("/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc", 3),
    ("/usr/share/fonts/google-noto-cjk/NotoSansCJK-Regular.ttc", 3), ("C:/Windows/Fonts/msjh.ttc", 0),
    ("/System/Library/Fonts/PingFang.ttc", 0), ("/System/Library/Fonts/STHeiti Medium.ttc", 0),
)
CARD_W, CARD_H, FACE = 116, 96, 56
HEART, GAP_X, GAP_Y, MARGIN = 30, 34, 44, 30
LINE, BACK, CARD, ME = "#7f8591", "#2b2d31", "#3b3e45", "#f1c40f"


@dataclass(frozen=True)
class Person:
    name: str
    avatar: bytes | None = None


@lru_cache(1)
def font() -> ImageFont.FreeTypeFont | None:
    for path, index in FONTS:
        if Path(path).exists():
            try:
                return ImageFont.truetype(path, 16, index=index)
            except OSError as error:
                log.warning("無法讀取字型 %s：%s", path, error)
    return None


def fit(name: str) -> str:
    """去掉字型沒有的字（例如表情符號），太長就截斷。"""
    missing = bytes(font().getmask("\uffff"))
    text = "".join(c for c in unicodedata.normalize("NFKC", name) if c == " " or c.isprintable() and bytes(font().getmask(c)) != missing).strip() or "？"
    if font().getlength(text) <= CARD_W - 10:
        return text
    while font().getlength(text + "…") > CARD_W - 10:
        text = text[:-1]
    return text + "…"


def face(person: Person) -> Image.Image:
    size = (FACE, FACE)
    picture = None
    if person.avatar:
        try:
            with Image.open(io.BytesIO(person.avatar)) as source:
                picture = ImageOps.fit(source.convert("RGB"), size, Image.LANCZOS)
        except (OSError, ValueError, Image.DecompressionBombError):
            log.debug("無法讀取頭像")
    if picture is None:
        picture = Image.new("RGB", size, "#5865f2")
        ImageDraw.Draw(picture).text((FACE / 2, FACE / 2), fit(person.name)[0], font=font(), fill="white", anchor="mm")
    mask = Image.new("L", (FACE * 4, FACE * 4))
    ImageDraw.Draw(mask).ellipse((0, 0, FACE * 4 - 1, FACE * 4 - 1), fill=255)
    picture.putalpha(mask.resize(size, Image.LANCZOS))
    return picture


def members(ties: Ties, user: int) -> list[int]:
    """圖上會出現的所有人。"""
    found = [user, ties.partner(user)]
    for elder in (ties.parent(user), ties.parent(ties.parent(user))):
        found += [elder, ties.partner(elder)]
    for child in ties.household(user):
        found += [child, ties.partner(child)]
        for grandchild in ties.household(child):
            found += [grandchild, ties.partner(grandchild)]
    return list(dict.fromkeys(x for x in found if x is not None))


def draw_tree(ties: Ties, user: int, people: dict[int, Person]) -> bytes:
    def width(x: int) -> int:
        return CARD_W * 2 + HEART if ties.partner(x) else CARD_W

    children = list(dict.fromkeys(ties.household(user)))
    stacks = {c: list(dict.fromkeys(ties.household(c))) for c in children}
    # 孫子女直排在父母下面，左邊留位置畫線
    columns = {c: max([width(c)] + [width(g) + 20 for g in stacks[c]]) for c in children}
    elders = [x for x in (ties.parent(ties.parent(user)), ties.parent(user)) if x is not None]
    total = max(sum(columns.values()) + GAP_X * max(0, len(children) - 1), *(width(x) for x in [*elders, user]))
    step = CARD_H + GAP_Y
    deepest = max((len(s) for s in stacks.values()), default=0)
    rows = len(elders) + 1 + bool(children)
    size = (total + MARGIN * 2, MARGIN * 2 + rows * step - GAP_Y + (GAP_Y + deepest * (CARD_H + 14) - 14 if deepest else 0))
    image = Image.new("RGB", size, BACK)
    d = ImageDraw.Draw(image)

    def card(x: int, left: float, top: float) -> None:
        d.rounded_rectangle((left, top, left + CARD_W, top + CARD_H), 12, fill=CARD, outline=ME if x == user else None, width=3)
        picture = face(people[x])
        image.paste(picture, (int(left + (CARD_W - FACE) / 2), int(top + 8)), picture)
        d.text((left + CARD_W / 2, top + CARD_H - 17), fit(people[x].name), font=font(), fill="white", anchor="mm")

    def couple(x: int, left: float, top: float) -> float:
        """畫一個人和配偶，回傳本人卡片的中心。"""
        card(x, left, top)
        if partner := ties.partner(x):
            card(partner, left + CARD_W + HEART, top)
            cx, cy = left + CARD_W + HEART / 2, top + CARD_H / 2
            d.ellipse((cx - 9, cy - 8, cx, cy + 1), fill="#ed4245")
            d.ellipse((cx, cy - 8, cx + 9, cy + 1), fill="#ed4245")
            d.polygon([(cx - 8, cy - 1), (cx + 8, cy - 1), (cx, cy + 10)], fill="#ed4245")
        return left + CARD_W / 2

    top, above = MARGIN, None  # above：上一代連線的起點
    for x in [*elders, user]:
        left = (size[0] - width(x)) / 2
        if above is not None:
            own, middle = left + CARD_W / 2, top - GAP_Y / 2
            d.line([(above, top - GAP_Y), (above, middle), (own, middle), (own, top)], fill=LINE, width=3)
        couple(x, left, top)
        above, top = size[0] / 2, top + step
    left = (size[0] - sum(columns.values()) - GAP_X * (len(children) - 1)) / 2
    for child in children:
        own, middle = left + CARD_W / 2, top - GAP_Y / 2
        d.line([(above, top - GAP_Y), (above, middle), (own, middle), (own, top)], fill=LINE, width=3)
        couple(child, left, top)
        y = top + step
        for grandchild in stacks[child]:
            d.line([(left + 6, top + CARD_H), (left + 6, y + CARD_H / 2), (left + 20, y + CARD_H / 2)], fill=LINE, width=3)
            couple(grandchild, left + 20, y)
            y += CARD_H + 14
        left += columns[child] + GAP_X
    buffer = io.BytesIO()
    image.save(buffer, "PNG")
    return buffer.getvalue()
