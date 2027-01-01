"""會動的水族箱圖片。"""

import io
import logging
import math
import random
from functools import lru_cache

from PIL import Image, ImageDraw

from .catalog import Loot

log = logging.getLogger(__name__)
WIDTH, HEIGHT, SAND = 480, 270, 34
FRAMES, FRAME_MS = 24, 130


@lru_cache(128)
def sprite(fish: Loot) -> Image.Image:
    """魚的圖片，越貴的魚越大。"""
    size = 34 + min(30, int(math.log10(fish.price + 1) * 10))
    try:
        if fish.image:
            with Image.open(fish.image) as source:
                image = source.convert("RGBA")
            image.thumbnail((size, size), Image.LANCZOS)
            return image
    except (OSError, ValueError, Image.DecompressionBombError) as error:
        log.warning("無法讀取魚的圖片 %s：%s", fish.image, error)
    image = Image.new("RGBA", (size, size * 2 // 3))
    d = ImageDraw.Draw(image)
    d.polygon([(size * 0.6, size / 3), (size - 1, 4), (size - 1, size * 2 // 3 - 5)], fill="#ff8a3d")
    d.ellipse((0, 2, size * 0.75, size * 2 // 3 - 3), fill="#ffb04d")
    d.ellipse((size * 0.15, size * 0.2, size * 0.24, size * 0.29), fill="black")
    return image


@lru_cache(1)
def background() -> Image.Image:
    image = Image.new("RGB", (WIDTH, HEIGHT))
    d = ImageDraw.Draw(image)
    for y in range(HEIGHT):
        t = y / HEIGHT
        d.line((0, y, WIDTH, y), fill=(int(70 - 55 * t), int(175 - 95 * t), int(225 - 75 * t)))
    d.rectangle((0, HEIGHT - SAND, WIDTH, HEIGHT), fill="#d9b779")
    shape = random.Random(4)
    for _ in range(90):
        x, y = shape.randrange(WIDTH), shape.randrange(HEIGHT - SAND + 3, HEIGHT)
        d.ellipse((x, y, x + 3, y + 2), fill=shape.choice(("#c49f60", "#ecd09b")))
    return image


def draw_aquarium(fish: dict[Loot, int]) -> bytes:
    """每隻魚來回游動，最後一格接回第一格。相同的魚群每次畫出來都一樣。"""
    place = random.Random(",".join(f"{f.id}{n}" for f, n in fish.items()))
    swimmers = []
    for f in (f for f, n in fish.items() for _ in range(n)):
        picture = sprite(f)
        reach = 0 if f.floor else place.randint(35, 110)
        margin = reach + picture.width // 2 + 4
        low = HEIGHT - SAND - picture.height // 2 - 12
        swimmers.append((
            f, picture, picture.transpose(Image.Transpose.FLIP_LEFT_RIGHT), place.randint(margin, WIDTH - margin),
            HEIGHT - SAND // 2 - picture.height // 2 - place.randint(0, 6) if f.floor else place.randint(picture.height // 2 + 14, low),
            reach, place.random() * math.tau,
        ))
    bubbles = [(place.randrange(WIDTH), place.randrange(HEIGHT - SAND), place.randint(2, 5)) for _ in range(9)]
    frames = []
    for i in range(FRAMES):
        turn = i / FRAMES * math.tau
        frame = background().copy()
        d = ImageDraw.Draw(frame)
        for x, y, r in bubbles:
            top = (y - i * (HEIGHT - SAND) / FRAMES) % (HEIGHT - SAND)
            d.ellipse((x - r, top - r, x + r, top + r), outline="#d8f3ff")
        for f, left, right, x, y, reach, phase in swimmers:
            moving_right = math.cos(turn + phase) > 0
            picture = right if moving_right and not f.floor else left
            px = x + reach * math.sin(turn + phase)
            py = y + (0 if f.floor else 4 * math.sin(2 * turn + phase))
            frame.paste(picture, (int(px - picture.width / 2), int(py - picture.height / 2)), picture)
        frames.append(frame)
    # 共用同一組顏色，檔案較小也不會閃爍
    palette = frames[0].quantize(128)
    small = [frame.quantize(palette=palette, dither=Image.Dither.NONE) for frame in frames]
    buffer = io.BytesIO()
    small[0].save(buffer, "GIF", save_all=True, append_images=small[1:], duration=FRAME_MS, loop=0)
    return buffer.getvalue()
