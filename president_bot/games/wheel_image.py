"""產生圓形轉盤的動圖。只負責畫面，結果由呼叫端決定。"""

import io
import math
from functools import lru_cache

from PIL import Image, ImageColor, ImageDraw, ImageFont

from . import casino as rules
from .roulette import RED

SIZE = 360
FRAMES = 48
FRAME_MS = 90
SPIN_SECONDS = FRAMES * FRAME_MS / 1000
COLORS = {"紅": "#c0392b", "黑": "#1e1e24", "綠": "#1e8449", "金": "#f1c40f"}
Segment = tuple[str, float, str]  # 文字、大小、顏色

# 歐式輪盤的實際號碼順序
POCKETS = (
    0, 32, 15, 19, 4, 21, 2, 25, 17, 34, 6, 27, 13, 36, 11, 30, 8, 23, 10, 5, 24, 16, 33, 1, 20, 14, 31, 9, 22, 18, 29,
    7, 28, 12, 35, 3, 26,
)
ROULETTE: tuple[Segment, ...] = tuple(
    (str(n), 1, COLORS["綠"] if n == 0 else COLORS["紅"] if n in RED else COLORS["黑"]) for n in POCKETS
)
# 把同倍率拆成數塊交錯排列，各倍率的總大小與 rules.WHEEL 一致
LUCKY_BLOCKS = (0, 50, 150, 0, 200, 50, 0, 500, 150, 50, 0, 1_000)
LUCKY_COLORS = {0: "#4a4a55", 50: "#2874a6", 150: "#1e8449", 200: "#ca6f1e", 500: "#7d3c98", 1_000: "#c0392b"}
LUCKY: tuple[Segment, ...] = tuple(
    (f"{m / 100:g}x", dict(rules.WHEEL)[m] / LUCKY_BLOCKS.count(m), LUCKY_COLORS[m]) for m in LUCKY_BLOCKS
)


@lru_cache(maxsize=2)
def _base(segments: tuple[Segment, ...]) -> Image.Image:
    """未旋轉的轉盤，第一塊從正上方開始順時針排列。先畫兩倍大以減少鋸齒。"""
    size = SIZE * 2
    image = Image.new("RGB", (size, size), "#2b2d31")
    draw = ImageDraw.Draw(image)
    box = (16, 16, size - 16, size - 16)
    total, start = sum(s[1] for s in segments), 0.0
    for label, weight, color in segments:
        sweep = weight / total * 360
        draw.pieslice(box, start - 90, start + sweep - 90, fill=color, outline=COLORS["金"], width=3)
        start += sweep
    start = 0.0
    for label, weight, _ in segments:
        sweep = weight / total * 360
        font = ImageFont.load_default(30 if sweep < 20 else 44)
        text = Image.new("L", (120, 60), 0)
        ImageDraw.Draw(text).text((60, 30), label, font=font, fill=255, anchor="mm")
        middle = start + sweep / 2
        # 太窄的區塊把字轉成直的，才放得下
        text = text.rotate((90 if sweep < 6 else 0) - middle, expand=True, resample=Image.Resampling.BICUBIC)
        radius = size * 0.375
        x = size / 2 + radius * math.sin(math.radians(middle))
        y = size / 2 - radius * math.cos(math.radians(middle))
        image.paste("white", (round(x - text.width / 2), round(y - text.height / 2)), text)
        start += sweep
    hub = size * 0.3
    draw.ellipse((size / 2 - hub, size / 2 - hub, size / 2 + hub, size / 2 + hub), fill="#5b3a1e", outline=COLORS["金"], width=6)
    draw.ellipse((size / 2 - 30, size / 2 - 30, size / 2 + 30, size / 2 + 30), fill=COLORS["金"])
    return image


def _frame(segments: tuple[Segment, ...], angle: float) -> Image.Image:
    turned = _base(segments).rotate(angle, resample=Image.Resampling.BILINEAR, fillcolor="#2b2d31")
    image = turned.resize((SIZE, SIZE), Image.Resampling.LANCZOS)
    middle = SIZE // 2
    ImageDraw.Draw(image).polygon([(middle - 12, 0), (middle + 12, 0), (middle, 24)], fill="white", outline="black")
    return image


def stop_angle(segments: tuple[Segment, ...], index: int) -> float:
    """讓第 index 塊停在正上方指針下的旋轉角度。"""
    total = sum(s[1] for s in segments)
    before, own = sum(s[1] for s in segments[:index]), segments[index][1]
    return (before + own * rules.rng.uniform(0.25, 0.75)) / total * 360


def spin(segments: tuple[Segment, ...], index: int) -> tuple[bytes, bytes]:
    """回傳 (旋轉動圖, 停止後的圖片)。耗時約一秒，應在背景執行緒呼叫。"""
    final = stop_angle(segments, index) + 360 * 4
    frames = []
    for i in range(FRAMES):
        progress = 1 - (1 - i / (FRAMES - 1)) ** 3  # 越轉越慢
        frames.append(_frame(segments, final * progress))
    palette = frames[-1].quantize(64)
    small = [f.quantize(palette=palette, dither=Image.Dither.NONE) for f in frames]
    gif, still = io.BytesIO(), io.BytesIO()
    small[0].save(gif, "GIF", save_all=True, append_images=small[1:], duration=[FRAME_MS] * (FRAMES - 1) + [10_000])
    frames[-1].save(still, "PNG")
    return gif.getvalue(), still.getvalue()


def spin_roulette(number: int) -> tuple[bytes, bytes]:
    return spin(ROULETTE, POCKETS.index(number))


def spin_lucky(multiplier: int) -> tuple[bytes, bytes]:
    blocks = [i for i, m in enumerate(LUCKY_BLOCKS) if m == multiplier]
    return spin(LUCKY, rules.rng.choice(blocks))
