"""讀取 content/catalog.toml 的卡牌、寵物、魚、獵物與工作清單。"""

import logging
import re
import tomllib
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

log = logging.getLogger(__name__)
CONTENT = Path(__file__).parents[1] / "content"
IMAGE_TYPES = (".png", ".jpg", ".jpeg", ".webp", ".gif")
MAX_IMAGE_BYTES = 8_000_000


class CatalogError(Exception):
    """清單內容有誤。"""


@dataclass(frozen=True)
class Rarity:
    name: str
    weight: float
    refund: int
    color: str
    emoji: str


@dataclass(frozen=True)
class Card:
    id: str
    name: str
    rarity: Rarity
    emoji: str
    text: str
    image: Path | None


@dataclass(frozen=True)
class Stage:
    level: int
    name: str
    emoji: str
    image: Path | None


@dataclass(frozen=True)
class Species:
    id: str
    name: str
    price: int
    stages: tuple[Stage, ...]

    def stage(self, level: int) -> Stage:
        return [s for s in self.stages if s.level <= level][-1]


@dataclass(frozen=True)
class Food:
    name: str
    emoji: str
    price: int
    satiety: int
    mood: int


@dataclass(frozen=True)
class Loot:
    """釣到的魚或打到的獵物。"""

    id: str
    name: str
    emoji: str
    weight: float
    price: int
    image: Path | None
    area: str | None = None  # 獵物出現的地區，魚沒有
    tank: bool = False  # 可以放進水族箱
    floor: bool = False  # 待在水底


@dataclass(frozen=True)
class Area:
    name: str
    emoji: str
    success: int
    injury: int


@dataclass(frozen=True)
class Job:
    name: str
    emoji: str
    need: int
    wage: int


@dataclass(frozen=True)
class Catalog:
    draw_price: int
    rarities: dict[str, Rarity]
    cards: dict[str, Card]
    pets: dict[str, Species]
    foods: dict[str, Food]
    loot: dict[str, Loot]  # 魚與獵物，id 不能重複
    areas: dict[str, Area]
    jobs: dict[str, Job]


class Reader:
    """從一段設定取值，寫錯時指出是哪一段的哪個欄位。"""

    def __init__(self, folder: Path, data: dict, where: str):
        self.folder, self.data, self.where = folder, data, where

    def fail(self, text: str):
        raise CatalogError(f"catalog.toml 的{self.where}：{text}")

    def text(self, key: str, default: str | None = None, limit: int = 80) -> str:
        value = self.data.get(key, default)
        if not isinstance(value, str) or (default is None and not value.strip()) or len(value) > limit:
            self.fail(f"{key} 必須是 1 到 {limit} 個字的文字")
        return value.strip()

    def number(self, key: str, low: int, whole: bool = True) -> float:
        value = self.data.get(key)
        if isinstance(value, bool) or not isinstance(value, int if whole else (int, float)) or value < low:
            self.fail(f"{key} 必須是 {low} 以上的{'整數' if whole else '數字'}")
        return value

    def flag(self, key: str, default: bool) -> bool:
        value = self.data.get(key, default)
        if not isinstance(value, bool):
            self.fail(f"{key} 必須是 true 或 false")
        return value

    def id(self) -> str:
        value = self.text("id")
        if not re.fullmatch(r"[A-Za-z0-9_]+", value):
            self.fail("id 只能用英文、數字和底線")
        return value

    def image(self) -> Path | None:
        name = self.text("image", "", 200)
        if not name:
            return None
        root = (self.folder / "images").resolve()
        path = (root / name).resolve()
        if not path.is_relative_to(root) or path.suffix.lower() not in IMAGE_TYPES:
            self.fail(f"image 必須是 images 資料夾內的 {'、'.join(IMAGE_TYPES)} 檔案")
        if not path.is_file():
            log.warning("找不到%s的圖片：%s", self.where, path)
            return None
        if path.stat().st_size > MAX_IMAGE_BYTES:
            log.warning("%s的圖片超過 8 MB，不會顯示：%s", self.where, path)
            return None
        return path


def load_catalog(folder: Path = CONTENT) -> Catalog:
    path = folder / "catalog.toml"
    try:
        data = tomllib.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        raise CatalogError(f"找不到 {path}") from None
    except (tomllib.TOMLDecodeError, UnicodeDecodeError) as error:
        raise CatalogError(f"catalog.toml 格式錯誤：{error}") from None

    def each(key: str, title: str):
        rows = data.get(key)
        if not isinstance(rows, list) or not rows or not all(isinstance(r, dict) for r in rows):
            raise CatalogError(f"catalog.toml 至少要有一段 [[{key}]]")
        for i, row in enumerate(rows, 1):
            yield Reader(folder, row, f"第 {i} 個{title}（{row.get('name', '沒有名稱')}）")

    def collect(result: dict, key: str, item, reader: Reader) -> None:
        if key in result or any(item.name == other.name for other in result.values()):
            reader.fail("id 或名稱重複了")
        result[key] = item

    draw = data.get("draw")
    price = Reader(folder, draw if isinstance(draw, dict) else {}, " [draw]").number("price", 1)
    rarities, cards, pets, foods = {}, {}, {}, {}
    for r in each("rarities", "稀有度"):
        color = r.text("color")
        if not re.fullmatch(r"#[0-9A-Fa-f]{6}", color):
            r.fail("color 必須像 #42a5f5")
        rarity = Rarity(r.text("name", limit=10), r.number("weight", 0, whole=False), r.number("refund", 0), color, r.text("emoji", "▫️"))
        collect(rarities, rarity.name, rarity, r)
    for r in each("cards", "卡牌"):
        rarity = rarities.get(r.text("rarity"))
        if rarity is None:
            r.fail(f"沒有 {r.text('rarity')} 這個稀有度")
        card = Card(r.id(), r.text("name", limit=40), rarity, r.text("emoji", "🎴"), r.text("text", "", 500), r.image())
        collect(cards, card.id, card, r)
    if not any(c.rarity.weight for c in cards.values()):
        raise CatalogError("catalog.toml 沒有任何可以抽到的卡牌，請檢查稀有度的 weight")
    for r in each("pets", "寵物"):
        rows = r.data.get("stages")
        if not isinstance(rows, list) or not rows or not all(isinstance(x, dict) for x in rows):
            r.fail("至少要有一個 stages")
        stages = []
        for row in rows:
            s = Reader(folder, row, f"{r.where}的成長階段")
            stages.append(Stage(s.number("level", 1), s.text("name", limit=40), s.text("emoji", "🐾"), s.image()))
        levels = [s.level for s in stages]
        if levels[0] != 1 or levels != sorted(set(levels)):
            r.fail("stages 的 level 必須從 1 開始，由小到大")
        species = Species(r.id(), r.text("name", limit=40), r.number("price", 0), tuple(stages))
        collect(pets, species.id, species, r)
    for r in each("foods", "食物"):
        food = Food(r.text("name", limit=40), r.text("emoji", "🍽️"), r.number("price", 0), r.number("satiety", 0), r.number("mood", 0))
        collect(foods, food.name, food, r)
    if len(foods) > 25:
        raise CatalogError("catalog.toml 的食物最多 25 種")
    loot, areas, jobs = {}, {}, {}
    for r in each("fish", "魚"):
        item = Loot(
            r.id(), r.text("name", limit=40), r.text("emoji", "🐟"), r.number("weight", 0, whole=False), r.number("price", 0), r.image(),
            tank=r.flag("tank", True), floor=r.flag("floor", False),
        )
        collect(loot, item.id, item, r)
    for r in each("areas", "打獵地區"):
        area = Area(r.text("name", limit=20), r.text("emoji", "🏞️"), r.number("success", 0), r.number("injury", 0))
        if area.success > 100:
            r.fail("success 不能超過 100")
        collect(areas, area.name, area, r)
    for r in each("animals", "獵物"):
        item = Loot(
            r.id(), r.text("name", limit=40), r.text("emoji", "🐾"), r.number("weight", 0, whole=False), r.number("price", 0), r.image(),
            area=r.text("area"),
        )
        if item.area not in areas:
            r.fail(f"沒有 {item.area} 這個地區")
        collect(loot, item.id, item, r)
    for place in (None, *areas):
        if not any(x.weight for x in loot.values() if x.area == place):
            raise CatalogError(f"catalog.toml 的{place or '釣魚'}沒有任何可以得到的東西，請檢查 weight")
    for r in each("jobs", "工作"):
        job = Job(r.text("name", limit=40), r.text("emoji", "💼"), r.number("need", 0), r.number("wage", 1))
        collect(jobs, job.name, job, r)
    if not any(j.need == 0 for j in jobs.values()):
        raise CatalogError("catalog.toml 至少要有一個 need = 0 的工作")
    if len(jobs) > 25 or len(areas) > 5:
        raise CatalogError("catalog.toml 的工作最多 25 種，打獵地區最多 5 個")
    return Catalog(price, rarities, cards, pets, foods, loot, areas, jobs)


@lru_cache(1)
def catalog() -> Catalog:
    return load_catalog()
