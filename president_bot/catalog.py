"""讀取 content 資料夾裡的各種清單。"""

import logging
import re
import tomllib
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

from .abilities import ABILITIES

log = logging.getLogger(__name__)
CONTENT = Path(__file__).parents[1] / "content"
EXAMPLES_ONLY = False  # 測試時打開，不受自己改過的清單影響
IMAGE_TYPES = (".png", ".jpg", ".jpeg", ".webp", ".gif")
MAX_IMAGE_BYTES = 8_000_000
# 每個檔案裡有哪些設定
FILES = {
    "cards.toml": ("draw", "rarities", "cards"), "pets.toml": ("pets", "foods"), "equipment.toml": ("equipment",), "estate.toml": ("properties",),
    "vet.toml": ("illnesses", "treatments"), "columbarium.toml": ("niches",), "fish.toml": ("fish",),
    "animals.toml": ("areas", "animals"), "jobs.toml": ("jobs",), "monsters.toml": ("monsters",), "hunters.toml": ("hunters",), "shop.toml": ("shop",),
}
GEAR_TYPES = ("heat", "cool", "humid", "dry", "controller", "box", "toy")
TREATMENT_TYPES = ("checkup", "cure", "vaccine")
GOOD_TYPES = ("weapon", "bait", "heist_chance", "heist_alarm", "heist_loot", "refresh", "summon", "announce", "money", "role", "license")
ELEMENTS = {"物理": "👊", "火焰": "🔥", "冰霜": "❄️", "雷電": "⚡", "神聖": "🌟", "劇毒": "🧪"}
ACTIVE_SKILLS = ("hit", "poison", "stun", "break", "taunt", "shield", "heal", "boost")
LASTING_SKILLS = ("poison", "break", "taunt", "shield", "boost")
PASSIVE_SKILLS = ("damage", "crit", "dodge", "tough", "healing")
MONSTER_SKILLS = ("smash", "stun", "heal")
MAX_SKILL_LEVEL = 5
MAX_POWER = {"bait": 5, "heist_chance": 30, "heist_loot": 200, "license": 100}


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
    note: str = ""
    weight: float = 10  # 在大廳出現的比重
    hunger: float = 4  # 每小時減少的飽食度
    boredom: float = 3  # 每小時減少的心情
    starve: float = 24  # 飽食度歸零後撐多久（小時）
    sad: float = 0  # 心情歸零後撐多久，0 代表不會因此死亡
    lonely: float = 0  # 多久沒人看會暴斃，0 代表不會
    temp: tuple[float, float] | None = None  # 適合的溫度
    temp_hours: float = 12  # 溫度不適合時撐多久
    humid: tuple[float, float] | None = None  # 適合的濕度（%）
    humid_hours: float = 48  # 濕度不適合時撐多久
    mess: float = 1.5  # 每小時減少的清潔度
    foods: tuple[str, ...] = ()  # 吃的食物，空的代表都吃

    def stage(self, level: int) -> Stage:
        return [s for s in self.stages if s.level <= level][-1]


@dataclass(frozen=True)
class Equipment:
    """寵物設備，各種 type 的意義寫在 equipment.toml。"""

    id: str
    name: str
    emoji: str
    price: int
    type: str
    power: int
    days: int
    pets: tuple[str, ...]

    def fits(self, species: Species) -> bool:
        if self.pets:
            return species.id in self.pets
        if self.type in ("heat", "cool"):
            return species.temp is not None
        if self.type in ("humid", "dry"):
            return species.humid is not None
        return bool(species.temp or species.humid) if self.type in ("controller", "box") else True


@dataclass(frozen=True)
class Property:
    """房地產，各欄位的意義寫在 estate.toml。"""

    id: str
    name: str
    emoji: str
    region: str
    place: str
    price: int
    rent: int
    text: str
    image: Path | None
    pets: int
    winter: float
    summer: float
    swing: float
    humid: float
    mood: float
    spot: tuple[float, float] | None = None  # 緯度與經度
    guests: int = 5  # 私人頻道可以邀請幾人


@dataclass(frozen=True)
class Illness:
    id: str
    name: str
    emoji: str
    hours: float
    weight: float
    pets: tuple[str, ...]
    text: str


@dataclass(frozen=True)
class Treatment:
    """獸醫的治療，各欄位的意義寫在 vet.toml。"""

    id: str
    name: str
    emoji: str
    type: str
    percent: float
    success: int
    danger: int
    cures: tuple[str, ...]
    days: int
    text: str


@dataclass(frozen=True)
class Niche:
    """靈骨塔的塔位。"""

    id: str
    name: str
    emoji: str
    price: int
    text: str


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
    train: str = ""  # 工作時訓練的能力


@dataclass(frozen=True)
class Monster:
    id: str
    name: str
    emoji: str
    hp: int
    reward: int
    minutes: int
    weight: float
    image: Path | None
    attack: int = 0
    weak: str = ""
    skill: str = ""  # 大招的名稱
    skill_type: str = ""


@dataclass(frozen=True)
class Skill:
    """打怪技能，各種 type 的意義寫在 hunters.toml。"""

    name: str
    emoji: str
    type: str
    power: int
    growth: int
    level: int
    cooldown: int
    seconds: int
    hits: int
    element: str

    def at(self, level: int) -> int:
        return self.power + self.growth * (level - 1)


@dataclass(frozen=True)
class HunterJob:
    """打怪的職業，最後一個技能是被動。"""

    id: str
    name: str
    emoji: str
    element: str
    hp: int
    attack: int
    text: str
    skills: tuple[Skill, ...]


@dataclass(frozen=True)
class Good:
    """商店的商品，各種 type 的意義寫在 shop.toml。"""

    id: str
    name: str
    emoji: str
    price: int
    type: str
    text: str
    image: Path | None
    power: int = 0
    uses: int = 1
    low: int = 0
    high: int = 0
    role: str = ""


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
    monsters: dict[str, Monster]
    hunters: dict[str, HunterJob]
    shop: dict[str, Good]
    equipment: dict[str, Equipment]
    properties: dict[str, Property]
    illnesses: dict[str, Illness]
    treatments: dict[str, Treatment]
    niches: dict[str, Niche]


class Reader:
    """從一段設定取值，寫錯時指出是哪一段的哪個欄位。"""

    def __init__(self, folder: Path, data: dict, where: str):
        self.folder, self.data, self.where = folder, data, where

    def fail(self, text: str):
        raise CatalogError(f"{self.where}：{text}")

    def text(self, key: str, default: str | None = None, limit: int = 80) -> str:
        value = self.data.get(key, default)
        if not isinstance(value, str) or (default is None and not value.strip()) or len(value) > limit:
            self.fail(f"{key} 必須是 1 到 {limit} 個字的文字")
        return value.strip()

    def number(self, key: str, low: float, whole: bool = True, default: float | None = None) -> float:
        value = self.data.get(key, default)
        if isinstance(value, bool) or not isinstance(value, int if whole else (int, float)) or value < low:
            self.fail(f"{key} 必須是 {low} 以上的{'整數' if whole else '數字'}")
        return value

    def range(self, key: str) -> tuple[float, float] | None:
        value = self.data.get(key)
        if value is None:
            return None
        if not isinstance(value, list) or len(value) != 2 or any(type(x) not in (int, float) for x in value) or value[0] >= value[1]:
            self.fail(f"{key} 必須是 [最低, 最高]")
        return tuple(value)

    def names(self, key: str, allowed: dict, hint: str) -> tuple[str, ...]:
        value = self.data.get(key, [])
        if not isinstance(value, list) or not all(isinstance(x, str) and x in allowed for x in value):
            self.fail(f"{key} 只能填{hint}")
        return tuple(value)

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


def example(path: Path) -> Path:
    """shop.toml 的範例是 shop.example.toml。"""
    return path.with_suffix(".example.toml")


def read_file(path: Path) -> dict:
    """讀取清單，還沒建立自己的版本時使用範例。"""
    source = path
    if (EXAMPLES_ONLY or not path.exists()) and example(path).exists():
        source = example(path)
        log.info("使用範例清單 %s", source.name)
    try:
        return tomllib.loads(source.read_text(encoding="utf-8"))
    except FileNotFoundError:
        raise CatalogError(f"找不到 {path}") from None
    except (tomllib.TOMLDecodeError, UnicodeDecodeError) as error:
        raise CatalogError(f"{source.name} 格式錯誤：{error}") from None


def _element(r: Reader, default: str | None = None) -> str:
    if (value := r.text("element", default)) not in ELEMENTS:
        r.fail(f"element 必須是 {'、'.join(ELEMENTS)} 其中之一")
    return value


def _skills(r: Reader) -> tuple[Skill, ...]:
    rows, skills = r.data.get("skills"), []
    if not isinstance(rows, list) or len(rows) != 4 or not all(isinstance(x, dict) for x in rows):
        r.fail("skills 必須剛好 4 個：3 個主動，最後 1 個被動")
    for i, row in enumerate(rows):
        s = Reader(r.folder, row, f"{r.where}的第 {i + 1} 個技能")
        kind, allowed = s.text("type"), ACTIVE_SKILLS if i < 3 else PASSIVE_SKILLS
        if kind not in allowed:
            s.fail(f"type 必須是 {'、'.join(allowed)} 其中之一")
        skill = Skill(
            s.text("name", limit=20), s.text("emoji", "✨"), kind, s.number("power", 1), s.number("growth", 0), s.number("level", 1),
            s.number("cooldown", 10) if i < 3 else 0, s.number("seconds", 5) if kind in LASTING_SKILLS else 0, s.number("hits", 1, default=1),
            _element(s, r.data["element"]),
        )
        if kind in ("taunt", "shield", "dodge") and skill.at(MAX_SKILL_LEVEL) > 80:
            s.fail("減傷與閃避升到滿級不能超過 80%")
        skills.append(skill)
    return tuple(skills)


def load_catalog(folder: Path = CONTENT) -> Catalog:
    data = {name: read_file(folder / name) for name in FILES}
    source = {key: name for name, keys in FILES.items() for key in keys}

    def each(key: str, title: str):
        rows = data[source[key]].get(key)
        if not isinstance(rows, list) or not rows or not all(isinstance(r, dict) for r in rows):
            raise CatalogError(f"{source[key]} 至少要有一段 [[{key}]]")
        for i, row in enumerate(rows, 1):
            yield Reader(folder, row, f"{source[key]} 的第 {i} 個{title}（{row.get('name', '沒有名稱')}）")

    def collect(result: dict, key: str, item, reader: Reader) -> None:
        if key in result or any(item.name == other.name for other in result.values()):
            reader.fail("id 或名稱重複了")
        result[key] = item

    draw = data["cards.toml"].get("draw")
    price = Reader(folder, draw if isinstance(draw, dict) else {}, "cards.toml 的 [draw]").number("price", 1)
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
        raise CatalogError("cards.toml 沒有任何可以抽到的卡牌，請檢查稀有度的 weight")
    for r in each("foods", "食物"):
        food = Food(r.text("name", limit=40), r.text("emoji", "🍽️"), r.number("price", 0), r.number("satiety", 0), r.number("mood", 0))
        collect(foods, food.name, food, r)
    if len(foods) > 25:
        raise CatalogError("pets.toml 的食物最多 25 種")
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
        base = Species("", "", 0, ())
        limits = {"weight": 0, "hunger": 0, "boredom": 0, "starve": 1, "sad": 0, "lonely": 0, "temp_hours": 1, "humid_hours": 1, "mess": 0}
        care = {key: r.number(key, low, whole=False, default=getattr(base, key)) for key, low in limits.items()}
        species = Species(
            r.id(), r.text("name", limit=40), r.number("price", 0), tuple(stages), note=r.text("note", "", 200),
            temp=r.range("temp"), humid=r.range("humid"), foods=r.names("foods", foods, "、".join(foods)), **care,
        )
        collect(pets, species.id, species, r)
    equipment = {}
    for r in each("equipment", "設備"):
        kind, users = r.text("type"), r.names("pets", pets, " pets.toml 裡的 id")
        if kind not in GEAR_TYPES:
            r.fail(f"type 必須是 {'、'.join(GEAR_TYPES)} 其中之一")
        gear = Equipment(
            r.id(), r.text("name", limit=40), r.text("emoji", "🔧"), r.number("price", 0), kind,
            0 if kind == "controller" else r.number("power", 1), r.number("days", 1), users,
        )
        if kind in ("toy", "box") and gear.power > 90:
            r.fail(f"{kind} 的 power 不能超過 90")
        collect(equipment, gear.id, gear, r)
    if len(equipment) > 25:
        raise CatalogError("equipment.toml 的設備最多 25 種")
    illnesses, treatments, niches = {}, {}, {}
    for r in each("illnesses", "疾病"):
        item = Illness(
            r.id(), r.text("name", limit=20), r.text("emoji", "🤒"), r.number("hours", 1, whole=False), r.number("weight", 0, whole=False),
            r.names("pets", pets, " pets.toml 裡的 id"), r.text("text", "", 200),
        )
        collect(illnesses, item.id, item, r)
    for r in each("treatments", "治療"):
        item = Treatment(
            r.id(), r.text("name", limit=20), r.text("emoji", "🩺"), r.text("type"), r.number("percent", 0, whole=False),
            r.number("success", 1), r.number("danger", 0), r.names("cures", illnesses, "上面疾病的 id"), r.number("days", 1, default=30), r.text("text", "", 80),
        )
        if item.type not in TREATMENT_TYPES:
            r.fail(f"type 必須是 {'、'.join(TREATMENT_TYPES)} 其中之一")
        if item.success > 100 or item.danger > 100:
            r.fail("success 和 danger 不能超過 100")
        collect(treatments, item.id, item, r)
    for item in illnesses.values():
        if not any(item.id in x.cures for x in treatments.values() if x.type == "cure"):
            raise CatalogError(f"vet.toml 沒有可以治好{item.name}的治療")
    if len(treatments) > 25:
        raise CatalogError("vet.toml 的治療最多 25 種")
    for r in each("niches", "塔位"):
        item = Niche(r.id(), r.text("name", limit=40), r.text("emoji", "🪦"), r.number("price", 0), r.text("text", "", 80))
        collect(niches, item.id, item, r)
    if len(niches) > 25:
        raise CatalogError("columbarium.toml 的塔位最多 25 種")
    properties = {}
    for r in each("properties", "房地產"):
        home = Property(
            r.id(), r.text("name", limit=40), r.text("emoji", "🏠"), r.text("region", limit=10), r.text("place", limit=10),
            r.number("price", 0, default=0), r.number("rent", 0), r.text("text", "", 200), r.image(), r.number("pets", 1, default=3),
            **{key: r.number(key, low, whole=False, default=base) for key, low, base in (
                ("winter", -30, 0), ("summer", -30, 0), ("swing", 0, 100), ("humid", -100, 0), ("mood", -100, 0),
            )},
            spot=(r.number("lat", -90, whole=False), r.number("lon", -180, whole=False)) if {"lat", "lon"} & set(r.data) else None,
            guests=r.number("guests", 1, default=5),
        )
        if home.spot and not (abs(home.spot[0]) <= 90 and abs(home.spot[1]) <= 180):
            r.fail("lat 或 lon 超出範圍")
        if home.pets > 10:
            r.fail("pets 不能超過 10")
        if home.guests > 25:
            r.fail("guests 不能超過 25")
        if home.mood > 90:
            r.fail("mood 不能超過 90")
        collect(properties, home.id, home, r)
    regions = {h.region for h in properties.values()}
    if len(regions) > 25 or any(sum(h.region == x for h in properties.values()) > 25 for x in regions):
        raise CatalogError("estate.toml 最多 25 個地區，每個地區最多 25 間")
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
            raise CatalogError(f"{f'animals.toml 的{place}' if place else 'fish.toml '}沒有任何可以得到的東西，請檢查 weight")
    for r in each("jobs", "工作"):
        job = Job(r.text("name", limit=40), r.text("emoji", "💼"), r.number("need", 0), r.number("wage", 1), r.text("train", ""))
        if job.train and job.train not in ABILITIES:
            r.fail(f"train 必須是 {'、'.join(ABILITIES)} 其中之一")
        collect(jobs, job.name, job, r)
    if not any(j.need == 0 for j in jobs.values()):
        raise CatalogError("jobs.toml 至少要有一個 need = 0 的工作")
    if len(jobs) > 25:
        raise CatalogError("jobs.toml 的工作最多 25 種")
    if len(areas) > 5:
        raise CatalogError("animals.toml 的打獵地區最多 5 個")
    monsters, hunters, shop = {}, {}, {}
    for r in each("monsters", "怪物"):
        skill, kind = r.text("skill", "", 30), r.text("skill_type", "")
        if (kind not in MONSTER_SKILLS) if skill else kind:
            r.fail(f"skill 與 skill_type 要一起填，skill_type 必須是 {'、'.join(MONSTER_SKILLS)} 其中之一")
        if (weak := r.text("weak", "")) and weak not in ELEMENTS:
            r.fail(f"weak 必須是 {'、'.join(ELEMENTS)} 其中之一")
        monster = Monster(
            r.id(), r.text("name", limit=40), r.text("emoji", "👾"), r.number("hp", 1), r.number("reward", 1), r.number("minutes", 1),
            r.number("weight", 0, whole=False), r.image(), r.number("attack", 0, default=0), weak, skill, kind,
        )
        collect(monsters, monster.id, monster, r)
    if not any(m.weight for m in monsters.values()):
        raise CatalogError("monsters.toml 沒有任何會出現的怪物，請檢查 weight")
    for r in each("hunters", "職業"):
        job = HunterJob(
            r.id(), r.text("name", limit=20), r.text("emoji", "⚔️"), _element(r), r.number("hp", 1), r.number("attack", 1), r.text("text", "", 80), _skills(r)
        )
        collect(hunters, job.id, job, r)
    if len(hunters) > 25:
        raise CatalogError("hunters.toml 的職業最多 25 種")
    for r in each("shop", "商品"):
        kind, extra = r.text("type"), {}
        if kind not in GOOD_TYPES:
            r.fail(f"type 必須是 {'、'.join(GOOD_TYPES)} 其中之一")
        if kind in ("weapon", "bait", "heist_chance", "heist_loot"):
            extra = {"power": r.number("power", 1), "uses": r.number("uses", 1)}
            if extra["power"] > MAX_POWER.get(kind, extra["power"]):
                r.fail(f"{kind} 的 power 不能超過 {MAX_POWER[kind]}")
        elif kind == "license":
            extra = {"power": r.number("power", 1)}
            if extra["power"] > MAX_POWER[kind]:
                r.fail("license 的 power 不能超過 100")
        elif kind == "heist_alarm":
            extra = {"uses": r.number("uses", 1)}
        elif kind == "money":
            extra = {"low": r.number("low", 0), "high": r.number("high", 1)}
            if extra["low"] > extra["high"]:
                r.fail("low 不能大於 high")
        elif kind == "role":
            extra = {"role": r.text("role", limit=100)}
        good = Good(r.id(), r.text("name", limit=40), r.text("emoji", "📦"), r.number("price", 0), kind, r.text("text", "", 300), r.image(), **extra)
        collect(shop, good.id, good, r)
    if len(shop) > 25:
        raise CatalogError("shop.toml 的商品最多 25 種")
    return Catalog(price, rarities, cards, pets, foods, loot, areas, jobs, monsters, hunters, shop, equipment, properties, illnesses, treatments, niches)


@lru_cache(1)
def catalog() -> Catalog:
    return load_catalog()
