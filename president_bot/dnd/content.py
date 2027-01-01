"""讀取 DND 的清單。"""

from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

from ..catalog import CONTENT, CatalogError, Reader, read_file
from .dice import DiceError, roll

ABILITIES = ("力量", "敏捷", "體質", "智力", "感知", "魅力")
SKILLS = ("double", "sneak", "blast", "volley", "heal", "rage", "inspire")
NEED_DICE = ("sneak", "blast", "heal")
REWARDS = ("gold", "heal", "bless")
FILES = {"dnd_classes.toml": ("races", "classes"), "dnd_monsters.toml": ("monsters",), "dnd_dungeons.toml": ("dungeons", "events")}


@dataclass(frozen=True)
class Race:
    id: str
    name: str
    emoji: str
    bonus: tuple[tuple[str, int], ...]
    text: str


@dataclass(frozen=True)
class Job:
    """職業。"""

    id: str
    name: str
    emoji: str
    main: str
    order: tuple[str, ...]
    hit_die: int
    armor: int
    dex_cap: int
    weapon: str
    dice: str
    trained: tuple[str, ...]
    skill: str
    skill_type: str
    skill_dice: str
    text: str


@dataclass(frozen=True)
class Foe:
    id: str
    name: str
    emoji: str
    hp: int
    armor: int
    attack: int
    dice: str
    points: int
    save: int
    image: Path | None


@dataclass(frozen=True)
class Choice:
    text: str
    ability: str
    dc: int
    win: str
    lose: str


@dataclass(frozen=True)
class Event:
    text: str
    reward: str
    options: tuple[Choice, ...]


@dataclass(frozen=True)
class Dungeon:
    id: str
    name: str
    emoji: str
    level: int
    monsters: tuple[Foe, ...]
    boss: Foe
    rooms: int
    budget: float
    dc: int
    hurt: str
    gold: int
    exp: int
    text: str


@dataclass(frozen=True)
class World:
    races: dict[str, Race]
    jobs: dict[str, Job]
    foes: dict[str, Foe]
    dungeons: dict[str, Dungeon]
    events: tuple[Event, ...]


def _dice(r: Reader, key: str) -> str:
    text = r.text(key)
    try:
        roll(text)
    except DiceError:
        r.fail(f"{key} 必須像 1d8 或 2d6+3")
    return text


def _ability(r: Reader, key: str) -> str:
    if (value := r.text(key)) not in ABILITIES:
        r.fail(f"{key} 必須是 {'、'.join(ABILITIES)} 其中之一")
    return value


def load_world(folder: Path = CONTENT) -> World:
    data = {name: read_file(folder / name) for name in FILES}
    source = {key: name for name, keys in FILES.items() for key in keys}

    def each(key: str, title: str):
        rows = data[source[key]].get(key)
        if not isinstance(rows, list) or not rows or not all(isinstance(r, dict) for r in rows):
            raise CatalogError(f"{source[key]} 至少要有一段 [[{key}]]")
        if len(rows) > 25 and key != "events" and key != "monsters":
            raise CatalogError(f"{source[key]} 的{title}最多 25 種")
        for i, row in enumerate(rows, 1):
            yield Reader(folder, row, f"{source[key]} 的第 {i} 個{title}（{row.get('name', '沒有名稱')}）")

    def collect(result: dict, item, r: Reader) -> None:
        if item.id in result or any(item.name == x.name for x in result.values()):
            r.fail("id 或名稱重複了")
        result[item.id] = item

    races, jobs, foes, dungeons, events = {}, {}, {}, {}, []
    for r in each("races", "種族"):
        bonus = r.data.get("bonus", {})
        if not isinstance(bonus, dict) or not all(k in ABILITIES and type(v) is int for k, v in bonus.items()):
            r.fail('bonus 必須像 { "力量" = 2, "體質" = 1 }')
        collect(races, Race(r.id(), r.text("name", limit=20), r.text("emoji", "🧑"), tuple(bonus.items()), r.text("text", "", 80)), r)
    for r in each("classes", "職業"):
        kind, order = r.text("skill_type"), r.data.get("order")
        if kind not in SKILLS:
            r.fail(f"skill_type 必須是 {'、'.join(SKILLS)} 其中之一")
        if not isinstance(order, list) or sorted(map(str, order)) != sorted(ABILITIES):
            r.fail("order 必須剛好包含六種屬性")
        job = Job(
            r.id(), r.text("name", limit=20), r.text("emoji", "⚔️"), _ability(r, "main"), tuple(order), r.number("hit_die", 1), r.number("armor", 1),
            r.number("dex_cap", 0), r.text("weapon", limit=20), _dice(r, "dice"), r.names("trained", dict.fromkeys(ABILITIES), "六種屬性"),
            r.text("skill", limit=20), kind, _dice(r, "skill_dice") if kind in NEED_DICE else "", r.text("text", "", 80),
        )
        collect(jobs, job, r)
    for r in each("monsters", "怪物"):
        foe = Foe(
            r.id(), r.text("name", limit=20), r.text("emoji", "👾"), r.number("hp", 1), r.number("armor", 1), r.number("attack", 0), _dice(r, "dice"),
            r.number("points", 0), r.number("save", -5), r.image(),
        )
        collect(foes, foe, r)
    for r in each("dungeons", "地下城"):
        boss = foes.get(r.text("boss"))
        if boss is None:
            r.fail("boss 必須是 dnd_monsters.toml 裡的 id")
        names = r.names("monsters", foes, " dnd_monsters.toml 裡的 id")
        if not names or not all(foes[x].points for x in names):
            r.fail("monsters 至少要有一種怪物，而且 points 都要大於 0")
        dungeon = Dungeon(
            r.id(), r.text("name", limit=30), r.text("emoji", "🏰"), r.number("level", 1), tuple(foes[x] for x in names), boss,
            r.number("rooms", 1), r.number("budget", 0.1, whole=False), r.number("dc", 0), _dice(r, "hurt"), r.number("gold", 0), r.number("exp", 0),
            r.text("text", "", 200),
        )
        if dungeon.rooms > 10:
            r.fail("rooms 不能超過 10")
        collect(dungeons, dungeon, r)
    for r in each("events", "事件"):
        rows = r.data.get("options")
        if not isinstance(rows, list) or len(rows) != 3 or not all(isinstance(x, dict) for x in rows):
            r.fail("options 必須剛好三個")
        if (reward := r.text("reward")) not in REWARDS:
            r.fail(f"reward 必須是 {'、'.join(REWARDS)} 其中之一")
        options = []
        for row in rows:
            o = Reader(folder, row, f"{r.where}的選項")
            options.append(Choice(o.text("text", limit=60), _ability(o, "ability"), o.number("dc", 1), o.text("win", limit=100), o.text("lose", limit=100)))
        events.append(Event(r.text("text", limit=200), reward, tuple(options)))
    return World(races, jobs, foes, dungeons, tuple(events))


@lru_cache(1)
def world() -> World:
    return load_world()
