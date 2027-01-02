"""為每個中文指令註冊一個功能相同的英文指令。"""

import copy

from discord import app_commands
from discord.utils import MISSING

# 中文名稱: 英文名稱，或 (英文名稱, {程式中的參數名稱: 英文選項名稱})
NAMES: dict[str, str | tuple[str, dict[str, str]]] = {
    "錢包": "wallet", "轉帳": "pay", "簽到": "daily", "排行榜": "leaderboard",
    "貸款": "loan", "貸款 借款": "borrow", "貸款 還款": "repay", "貸款 查詢": "status",
    "擲硬幣": "coinflip", "拉霸": "slots", "彈珠台": "plinko", "幸運轉盤": "wheel", "百家樂": "baccarat",
    "採地雷": ("mines", {"mine_count": "mines"}), "電梯": "elevator", "21點": "blackjack",
    "火箭飛天": "rocket", "賽馬": "horserace", "輪盤": "roulette", "吹牛": "liarsdice", "射龍門": ("dragongate", {"bet": "ante"}),
    "刮刮樂": "scratch", "刮刮樂 購買": ("buy", {"name": "edition"}), "刮刮樂 資訊": "info",
    "彩票": "lottery", "彩票 購買": ("buy", {"name": "game", "text": "numbers"}), "彩票 我的": "mine",
    "彩票 開獎結果": ("results", {"name": "game"}), "彩票 設定頻道": "channel",
    "下棋": "boardgame", "下棋 西洋棋": "chess", "下棋 象棋": "xiangqi", "下棋 圍棋": "go", "下棋 暗棋": "banqi", "大老二": "bigtwo", "麻將": "mahjong", "戰績": "record",
    "農場": "farm", "城市": "city", "能力": "abilities", "搶劫": ("heist", {"name": "target"}),
    "地下城": "dnd", "地下城 角色": "character", "地下城 冒險": ("adventure", {"name": "dungeon"}), "地下城 擲骰": ("roll", {"text": "dice"}),
    "釣魚": "fish", "打獵": "hunt", "工作": "work", "背包": "bag", "水族箱": "aquarium",
    "商店": "shop", "道具": "items", "怪物": "monster", "怪物 設定頻道": "channel", "怪物 召喚": "summon", "怪物 職業": "class",
    "卡牌": "card", "卡牌 抽卡": "draw", "卡牌 圖鑑": "album", "卡牌 查看": "view", "卡牌 分解": "recycle", "卡牌 交換": "trade", "卡牌 掉落": "drop",
    "家族": "family", "家族 資料": "profile", "家族 家譜": "tree", "家族 求婚": "marry", "家族 離婚": "divorce", "家族 領養": "adopt",
    "家族 斷絕關係": "disown", "家族 離家": "runaway", "家族 封鎖": "block", "家族 解除封鎖": "unblock", "家族 設定": "settings",
    "寵物": "pet", "寵物 領養": "adopt", "寵物 查看": "view", "寵物 放生": "release", "寵物 房地產": "estate", "寵物 獸醫": "vet", "寵物 靈骨塔": "columbarium", "寵物 設定大廳": "lobby", "寵物 拍賣": "auction",
    "點歌": ("play", {"text": "song", "amount": "bid"}), "加價": "boost", "佇列": "queue", "播放器": "player",
    "暫停": "pause", "跳過": "skip", "移除歌曲": "remove", "離開語音": "leave",
    "股票": "stock", "股票 列表": "list", "股票 走勢": "chart", "股票 買進": "buy", "股票 賣出": "sell",
    "股票 持股": "portfolio", "股票 定期定額": "dca", "股票 到價賣出": ("autosell", {"price": "target"}),
    "股票 到價買進": ("autobuy", {"price": "target"}),
    "股票 做多": "long", "股票 做空": "short", "股票 倉位": "positions", "股票 平倉": "close", "股票 委託": "orders", "股票 取消委託": "cancel", "股票 下市": "remove",
}


def _english(key: str) -> tuple[str, dict[str, str]]:
    value = NAMES[key]  # 新增指令時漏了英文名稱，啟動就會在這裡報錯
    return value if isinstance(value, tuple) else (value, {})


def _copy_command(command: app_commands.Command, parent: app_commands.Group | None) -> app_commands.Command:
    name, options = _english(command.qualified_name)
    # bindings 讓副本沿用同一個 cog；不寫回 cog，以免蓋掉原本的中文指令
    alias = command._copy_with(
        parent=parent, binding=command.binding, bindings={command.binding: command.binding}, set_on_binding=False
    )
    alias.name = name
    alias._params = {}
    for key, parameter in command._params.items():
        parameter = copy.copy(parameter)
        parameter._rename = options.get(key, MISSING)  # 沒指定就用程式中的英文參數名稱
        alias._params[key] = parameter
    return alias


def add_english(tree: app_commands.CommandTree) -> None:
    for command in tree.get_commands():
        if isinstance(command, app_commands.Group):
            group = app_commands.Group(
                name=_english(command.name)[0], description=command.description, guild_only=command.guild_only,
                default_permissions=command.default_permissions,
            )
            for child in command.commands:
                group.add_command(_copy_command(child, group))
            tree.add_command(group)
        elif isinstance(command, app_commands.Command):
            tree.add_command(_copy_command(command, None))
