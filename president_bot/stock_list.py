"""讀取 content/stocks.toml：有哪些股票、屬於哪一類、各類的參數。"""

from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

from .catalog import CONTENT, CatalogError, Reader, read_file

FILE = "stocks.toml"
CHAT, CASINO = "chat", "casino"
KINDS = {CHAT: "💬 聊天股", CASINO: "🎰 賭場股"}
# 設定檔裡的名稱: (下注時記錄的遊戲名稱, 莊家優勢 %)。優勢是玩家平均會輸多少，計算股價時會補回來，
# 不然越多人玩就一定越跌。寧可填少一點，填太多會變成大量下注就能推高股價
_GAMES = {
    "擲硬幣": ("🪙 擲硬幣", 0), "拉霸": ("🎰 拉霸", 4), "彈珠台": ("📍 彈珠台", 3), "幸運轉盤": ("🎡 幸運轉盤", 5), "百家樂": ("🃏 百家樂", 1),
    "採地雷": ("💣 採地雷", 3), "電梯": ("🛗 電梯", 3), "21點": ("♠️ 21 點", 1), "火箭飛天": ("🚀 火箭飛天", 3), "賽馬": ("🏇 賽馬", 3),
    "輪盤": ("🎯 輪盤", 2), "吹牛": ("🎲 吹牛", 0), "射龍門": ("🐉 射龍門", 0), "刮刮樂": ("刮刮樂", 30),
}
GAMES = {name: title for name, (title, _) in _GAMES.items()}
EDGES = dict(_GAMES.values())
# 各類的參數: (最小, 最大, 是否必須是整數)
RULES = {
    CHAT: {"sentiment": (0, 50, False), "chatters": (2, 100, True), "voice_impact": (0, 50, False), "voice_people": (1, 99, True), "noise": (0, 50, False), "leverage": (1, 5, True)},
    CASINO: {"profit": (0, 50, False), "full_profit": (1, 10**9, True), "activity": (0, 50, False), "players": (1, 100, True), "noise": (0, 50, False), "leverage": (1, 5, True)},
}
FIELDS = {CHAT: {"voice"}, CASINO: {"games"}}
COMMON = {"id", "name", "emoji", "type", "channel", "price", "text"}


@dataclass(frozen=True)
class StockEntry:
    id: str
    name: str
    emoji: str
    kind: str
    channel: str
    voice: str
    games: frozenset[str]  # 記錄用的遊戲名稱，空的代表全部
    price: int  # 元
    rules: dict[str, float]
    text: str = ""

    @property
    def title(self) -> str:
        return f"{self.emoji} {self.name}"

    def counts(self, game: str) -> bool:
        return game in (self.games or GAMES.values())


def _rules(r: Reader, kind: str, base: dict | None = None) -> dict[str, float]:
    result = {}
    for key, (low, high, whole) in RULES[kind].items():
        result[key] = r.number(key, low, whole=whole, default=base and base[key])
        if result[key] > high:
            r.fail(f"{key} 不能超過 {high}")
    return result


def _check_keys(r: Reader, allowed: set[str]) -> None:
    if unknown := set(r.data) - allowed:
        r.fail(f"不認得 {'、'.join(sorted(unknown))}，請檢查有沒有打錯字")


def load_stocks(folder: Path = CONTENT) -> dict[str, StockEntry]:
    data = read_file(folder / FILE)
    shared = {}
    for kind in KINDS:
        if not isinstance(data.get(kind), dict):
            raise CatalogError(f"{FILE} 缺少 [{kind}]")
        r = Reader(folder, data[kind], f"{FILE} 的 [{kind}]")
        _check_keys(r, set(RULES[kind]))
        shared[kind] = _rules(r, kind)
    rows = data.get("stocks", [])
    if not isinstance(rows, list) or not all(isinstance(x, dict) for x in rows):
        raise CatalogError(f"{FILE} 的 stocks 格式錯誤，每檔股票要用 [[stocks]] 開頭")
    found: dict[str, StockEntry] = {}
    for i, row in enumerate(rows, 1):
        r = Reader(folder, row, f"{FILE} 的第 {i} 檔股票")
        kind = r.text("type")
        if kind not in KINDS:
            r.fail(f"type 必須是 {'、'.join(KINDS)} 其中之一")
        _check_keys(r, COMMON | FIELDS[kind] | set(RULES[kind]))
        entry = StockEntry(
            r.id(), r.text("name", limit=20), r.text("emoji", "📈"), kind, r.text("channel", "", 100).lstrip("#"),
            r.text("voice", "", 100),
            frozenset(GAMES[x] for x in r.names("games", GAMES, "、".join(GAMES))), r.number("price", 1, default=100), _rules(r, kind, shared[kind]), r.text("text", "", 100),
        )
        if entry.price > 100_000:
            r.fail("price 不能超過 100000")
        if entry.id in found or entry.name in {x.name for x in found.values()}:
            r.fail("id 或 name 和其他股票重複")
        found[entry.id] = entry
    return found


@lru_cache(1)
def stock_list() -> dict[str, StockEntry]:
    return load_stocks()
