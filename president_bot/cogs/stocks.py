import asyncio
import logging
from dataclasses import dataclass
from datetime import datetime
from typing import Literal

import discord
from discord import app_commands
from discord.ext import commands, tasks

from ..sentiment import SentimentModel
from ..stock_list import CASINO, CHAT, KINDS, StockEntry, stock_list
from ..stock_market import (
    LIQUIDATE_PERCENT, MAX_LEVERAGE, MAX_MARGIN, UPDATE_MINUTES, CasinoReport, ChatReport, MarketError, MessageBox, Notice, Order, StockMarket, is_open, money,
)
from ..wallet import FEE_PERCENT, TAIPEI, GameResult

log = logging.getLogger(__name__)
COLOR = 0x3498DB
MAX_SHARES = 1_000_000
BARS = "▁▂▃▄▅▆▇█"


def sparkline(prices: list[int], width: int = 30) -> str:
    prices = prices[-width:]
    low, high = min(prices), max(prices)
    return "".join(BARS[(p - low) * 7 // (high - low)] if high > low else BARS[3] for p in prices)


def arrow(change: float) -> str:
    """依台灣習慣，紅漲綠跌。"""
    return f"{'🔴' if change > 0 else '🟢' if change < 0 else '⚪'} {change:+.2%}"


def voice_counts(channel) -> tuple[int, int]:
    """(沒有靜音也沒有拒聽的人數, 開直播的人數)，不含機器人。"""
    states = [m.voice for m in channel.members if not m.bot and m.voice]
    people = sum(not (v.self_mute or v.mute or v.self_deaf or v.deaf) for v in states)
    return people, sum(bool(v.self_stream) for v in states)


def find_channel(guild: discord.Guild, text: str, voice: bool = False):
    """用 ID 或名稱找頻道，找不到或同名時說明原因。"""
    if text.isdecimal() and (found := guild.get_channel(int(text))):
        return found
    channels = guild.voice_channels if voice else guild.text_channels
    found = [c for c in channels if c.name == text]
    if len(found) != 1:
        raise MarketError(f"有 {len(found)} 個頻道叫「{text}」，請改填頻道 ID" if found else f"找不到頻道「{text}」")
    return found[0]


@dataclass
class Listing:
    """已經找到頻道的股票。"""

    entry: StockEntry
    channel: int
    voice: int | None = None


async def stock_names(interaction: discord.Interaction, current: str) -> list[app_commands.Choice[str]]:
    market = interaction.client.get_cog("Stocks").market
    found = [s for s in market.all(interaction.guild_id) if current.strip().lower() in s.title.lower()]
    return [app_commands.Choice(name=f"{s.title}（{money(s.price)} 元）", value=s.stock_id) for s in found[:25]]


@app_commands.guild_only()
class Stocks(commands.GroupCog, group_name="股票", group_description="買賣聊天股與賭場股"):
    def __init__(self, bot, model=None, entries: dict[str, StockEntry] | None = None):
        self.bot = bot
        self.market = StockMarket(bot.wallet)
        self.entries = stock_list() if entries is None else entries
        self.chat_enabled = bot.config.stocks_enabled
        self.model = model or SentimentModel(bot.config.sentiment_model)
        self.listings: dict[str, Listing] = {}
        self.boxes: dict[int, MessageBox] = {}  # 頻道的訊息
        self.casino: dict[str, CasinoReport] = {}
        self.voice: dict[str, list[tuple[int, int]]] = {}
        self.slot = self.slot_of(datetime.now(TAIPEI))

    @staticmethod
    def slot_of(now: datetime) -> int:
        return int(now.timestamp()) // (UPDATE_MINUTES * 60)

    async def cog_load(self):
        if self.chat_enabled and any(e.kind == CHAT and e.channel for e in self.entries.values()):
            # 啟動時就載入，設定有誤可以立刻發現
            await asyncio.to_thread(self.model.load)
        self.bot.wallet.watchers.append(self.on_result)
        self.tick.start()

    async def cog_unload(self):
        self.tick.cancel()
        self.bot.wallet.watchers.remove(self.on_result)

    def connect(self, now: datetime) -> None:
        """找出清單裡每檔股票的頻道並上市。找不到的先暫停交易，不影響其他股票。"""
        guilds = [g for g in self.bot.guilds if self.bot.config.guild_id in (None, g.id)]
        for entry in self.entries.values():
            if not entry.channel:
                continue
            if entry.kind == CHAT and not self.chat_enabled:
                log.warning("%s沒有上市：聊天股需要在 .env 設定 STOCKS_ENABLED=1", entry.title)
                continue
            error: Exception | None = None
            for guild in guilds:
                try:
                    channel = find_channel(guild, entry.channel)
                    voice = find_channel(guild, entry.voice, True).id if entry.voice else None
                    self.market.list_stock(entry, guild.id, now)
                except MarketError as problem:
                    error = problem
                    continue
                self.listings[entry.id] = Listing(entry, channel.id, voice)
                break
            else:
                log.warning("%s沒有上市：%s", entry.title, error or "機器人不在任何伺服器")

    @commands.Cog.listener()
    async def on_message(self, message: discord.Message):
        if message.author.bot or not is_open(message.created_at):
            return
        if any(x.channel == message.channel.id and x.entry.kind == CHAT for x in self.listings.values()):
            self.boxes.setdefault(message.channel.id, MessageBox()).add(message.author.id, message.content)

    def on_result(self, result: GameResult, now: datetime | None = None) -> None:
        """賭局結算時累計到對應的賭場股。"""
        if not is_open(now or datetime.now(TAIPEI)):
            return
        for key, listing in self.listings.items():
            if listing.channel == result.channel and listing.entry.kind == CASINO and listing.entry.counts(result.game):
                self.casino.setdefault(key, CasinoReport()).add(result)

    @tasks.loop(seconds=60)
    async def tick(self):
        try:
            await self.step(datetime.now(TAIPEI))
        except Exception:
            log.exception("股價更新失敗")

    @tick.before_loop
    async def wait_ready(self):
        await self.bot.wait_until_ready()
        self.connect(datetime.now(TAIPEI))

    async def step(self, now: datetime) -> None:
        """每分鐘取樣語音人數；跨過 10 分鐘的整點時更新股價。"""
        slot = self.slot_of(now)
        if slot != self.slot:
            started, self.slot = self.slot, slot
            boxes, self.boxes = self.boxes, {}
            casino, self.casino = self.casino, {}
            voice, self.voice = self.voice, {}
            begin = datetime.fromtimestamp(started * UPDATE_MINUTES * 60, TAIPEI)
            if is_open(begin):
                end = datetime.fromtimestamp((started + 1) * UPDATE_MINUTES * 60, TAIPEI)
                await self.update_prices(end, boxes, casino, voice)
        await self.notify(self.market.run_plans(now))
        if is_open(now):
            for key, listing in self.listings.items():
                channel = self.bot.get_channel(listing.voice) if listing.voice else None
                if channel:
                    self.voice.setdefault(key, []).append(voice_counts(channel))

    async def chat_report(self, box: MessageBox | None, samples: list[tuple[int, int]]) -> ChatReport:
        users = list(box.users.values()) if box else []
        kinds = iter(await asyncio.to_thread(self.model.classify, [text for texts in users for text in texts]))
        chat = [[next(kinds) for _ in texts] for texts in users]
        people, streams = (sum(column) / len(samples) for column in zip(*samples))
        return ChatReport(chat, people, streams)

    async def update_prices(self, now: datetime, boxes: dict, casino: dict, voice: dict) -> None:
        # 賭場股不用等模型，先更新
        for key, listing in sorted(self.listings.items(), key=lambda x: x[1].entry.kind == CHAT):
            try:
                if listing.entry.kind == CASINO:
                    report = casino.get(key) or CasinoReport()
                else:
                    report = await self.chat_report(boxes.get(listing.channel), voice.get(key) or [(0, 0)])
                self.market.update(key, now, report)
                notices = self.market.run_liquidations(key) + self.market.run_targets(key)
            except Exception:
                log.exception("%s的股價更新失敗", listing.entry.title)
                continue
            await self.notify(notices)

    async def notify(self, notices: list[Notice]) -> None:
        """私訊委託結果。對方關閉私訊時就算了，仍可從持股與委託查看。"""
        for notice in notices:
            try:
                user = self.bot.get_user(notice.user_id) or await self.bot.fetch_user(notice.user_id)
                await user.send(f"{self.market.title(notice.stock_id)}　{notice.text}")
            except discord.HTTPException:
                log.info("無法私訊委託結果")

    async def admin_only(self, interaction: discord.Interaction) -> bool:
        if interaction.user.guild_permissions.manage_guild:
            return True
        await interaction.response.send_message("需要「管理伺服器」權限。", ephemeral=True)
        return False

    @app_commands.command(name="列表", description="查看所有股票的目前股價")
    async def show_all(self, interaction: discord.Interaction):
        stocks = self.market.all(interaction.guild_id)
        parts = ["🟢 開市中" if is_open(datetime.now(TAIPEI)) else "🔒 休市中（12:00 開市）"]
        for kind, title in KINDS.items():
            lines = [
                f"{s.title}　**{money(s.price)}** 元　{arrow(s.change)}　<#{self.listings[s.stock_id].channel}>"
                for s in stocks if s.stock_id in self.listings and self.listings[s.stock_id].entry.kind == kind
            ]
            if lines:
                parts.append(f"**{title}**\n" + "\n".join(lines))
        if stopped := [s for s in stocks if s.stock_id not in self.listings]:
            parts.append("**⏸️ 暫停交易**\n" + "\n".join(f"{s.title}　{money(s.price)} 元" for s in stopped))
        if not stocks:
            parts.append("還沒有股票上市。")
        embed = discord.Embed(title="📈 股票市場", description="\n\n".join(parts)[:4000], color=COLOR)
        embed.set_footer(text="每 10 分鐘更新｜每日漲跌停 50%｜紅漲綠跌")
        await interaction.response.send_message(embed=embed)

    @app_commands.command(name="走勢", description="查看股價走勢，與最近一期漲跌的原因")
    @app_commands.rename(stock="股票")
    @app_commands.autocomplete(stock=stock_names)
    async def trend(self, interaction: discord.Interaction, stock: str):
        found = self.market.find(interaction.guild_id, stock)
        listing, rows = self.listings.get(found.stock_id), self.market.history(found.stock_id)
        state = f"{KINDS[listing.entry.kind]}　<#{listing.channel}>" if listing else "⏸️ 暫停交易"
        if listing and listing.entry.text:
            state += f"\n*{listing.entry.text}*"
        embed = discord.Embed(
            title=f"📈 {found.title}", description=f"{state}\n# {money(found.price)} 元\n今日 {arrow(found.change)}", color=COLOR
        )
        if rows:
            prices, last = [row[1] for row in rows], rows[-1][2]
            embed.add_field(
                name="最近 5 小時", value=f"`{sparkline(prices)}`\n最高 {money(max(prices[-30:]))}｜最低 {money(min(prices[-30:]))}",
                inline=False,
            )
            if "profit" in last:
                embed.add_field(name="最近一期賭局", value=f"{last['players']} 人玩了 {last['bets']:,} 局，共下注 {last['stake']:,} 元\n玩家合計 **{last['profit']:+,}** 元（平均應為 {-last['expected']:+,} 元）")
            else:
                embed.add_field(name="最近一期訊息", value=f"正面 {last['positive']}｜負面 {last['negative']}｜無意義 {last['neutral']}\n{last['chatters']} 人聊天")
                if listing and listing.voice:
                    embed.add_field(name="語音", value=f"<#{listing.voice}> 平均 {last['voice']:.1f} 人，直播 {last['streams']:.1f} 人")
        await interaction.response.send_message(embed=embed)

    @app_commands.command(name="買進", description=f"以目前股價買進，另收 {FEE_PERCENT}% 手續費")
    @app_commands.rename(stock="股票", shares="股數")
    @app_commands.autocomplete(stock=stock_names)
    async def buy(
        self, interaction: discord.Interaction, stock: str, shares: app_commands.Range[int, 1, MAX_SHARES]
    ):
        found = self.market.find(interaction.guild_id, stock)
        cost, fee = self.market.buy(interaction.guild_id, interaction.user.id, found.stock_id, shares, datetime.now(TAIPEI))
        await interaction.response.send_message(f"🛒 {interaction.user.mention} 買進 {found.title} **{shares:,}** 股，花費 **{cost:,}** 元（含手續費 {fee:,} 元）")

    @app_commands.command(name="賣出", description="以目前股價賣出")
    @app_commands.rename(stock="股票", shares="股數")
    @app_commands.autocomplete(stock=stock_names)
    async def sell(
        self, interaction: discord.Interaction, stock: str, shares: app_commands.Range[int, 1, MAX_SHARES]
    ):
        found = self.market.find(interaction.guild_id, stock)
        income, profit = self.market.sell(
            interaction.guild_id, interaction.user.id, found.stock_id, shares, datetime.now(TAIPEI)
        )
        await interaction.response.send_message(
            f"💵 {interaction.user.mention} 賣出 {found.title} **{shares:,}** 股，收入 **{income:,}** 元（損益 {profit:+,}）"
        )

    @app_commands.command(name="持股", description="查看自己的持股與損益")
    async def portfolio(self, interaction: discord.Interaction):
        rows = self.market.holdings(interaction.guild_id, interaction.user.id)
        lines, value, cost = [], 0, 0
        for key, shares, paid, price in rows:
            worth = price * shares // 100
            value, cost = value + worth, cost + paid
            lines.append(f"{self.market.title(key)}　{shares:,} 股　市值 {worth:,} 元（{worth - paid:+,}）")
        text = "\n".join(lines[:30]) + f"\n\n總市值 **{value:,}** 元，未實現損益 **{value - cost:+,}** 元" if lines else "目前沒有持股。"
        await interaction.response.send_message(embed=discord.Embed(title="💼 我的持股", description=text, color=COLOR), ephemeral=True)

    @app_commands.command(name="定期定額", description="每天或每週 12:00 開市時，自動用固定金額買進")
    @app_commands.rename(stock="股票", amount="金額", every="週期")
    @app_commands.autocomplete(stock=stock_names)
    @app_commands.describe(amount=f"每次最多花多少錢，已包含 {FEE_PERCENT}% 手續費", every="預設每天")
    async def plan(
        self, interaction: discord.Interaction, stock: str,
        amount: app_commands.Range[int, 1, 10_000_000], every: Literal["每天", "每週"] = "每天",
    ):
        found = self.market.find(interaction.guild_id, stock)
        first = self.market.add_plan(
            interaction.guild_id, interaction.user.id, found.stock_id, amount, 7 if every == "每週" else 1, datetime.now(TAIPEI)
        )
        await interaction.response.send_message(
            f"📅 已設定{every}用 **{amount:,}** 元買進 {found.title}，第一次是 {first} 12:00。結果會私訊你。", ephemeral=True
        )

    @app_commands.command(name="到價賣出", description="股價漲到或跌到目標價時自動賣出")
    @app_commands.rename(stock="股票", price="目標價", shares="股數")
    @app_commands.autocomplete(stock=stock_names)
    @app_commands.describe(price="高於現價是停利，低於現價是停損", shares="不填則全部賣出")
    async def target(
        self, interaction: discord.Interaction, stock: str, price: app_commands.Range[float, 1, 100_000_000],
        shares: app_commands.Range[int, 1, MAX_SHARES] | None = None,
    ):
        found = self.market.find(interaction.guild_id, stock)
        cents = round(price * 100)
        above = self.market.add_target(interaction.guild_id, interaction.user.id, found.stock_id, cents, shares)
        amount = f"{shares:,} 股" if shares else "全部持股"
        await interaction.response.send_message(
            f"{'🎯 停利' if above else '🛑 停損'}：{found.title} {'漲到' if above else '跌到'} **{money(cents)}** 元時賣出{amount}。"
            "會以到價當下的股價成交，結果會私訊你。", ephemeral=True,
        )

    @app_commands.command(name="到價買進", description="股價漲到或跌到目標價時自動買進")
    @app_commands.rename(stock="股票", price="目標價", shares="股數")
    @app_commands.autocomplete(stock=stock_names)
    @app_commands.describe(price="低於現價是等便宜再買，高於現價是等突破再買", shares="到價時餘額不足會取消委託，不會先扣款")
    async def buy_target(
        self, interaction: discord.Interaction, stock: str, price: app_commands.Range[float, 1, 100_000_000],
        shares: app_commands.Range[int, 1, MAX_SHARES],
    ):
        found = self.market.find(interaction.guild_id, stock)
        cents = round(price * 100)
        above = self.market.add_target(interaction.guild_id, interaction.user.id, found.stock_id, cents, shares, buying=True)
        await interaction.response.send_message(
            f"🛒 {found.title} {'漲到' if above else '跌到'} **{money(cents)}** 元時買進 {shares:,} 股，另收 {FEE_PERCENT}% 手續費。"
            "現在不會扣款，會以到價當下的股價成交，結果會私訊你。", ephemeral=True,
        )

    # ---------- 槓桿 ----------
    async def open(self, interaction: discord.Interaction, stock: str, side: int, margin: int, leverage: int) -> None:
        found = self.market.find(interaction.guild_id, stock)
        position, fee = self.market.open_position(
            interaction.guild_id, interaction.user.id, found.stock_id, side, margin, leverage, datetime.now(TAIPEI)
        )
        await interaction.response.send_message(
            f"{position.title}：{interaction.user.mention} 以 **{money(position.entry)}** 元開倉 {found.title}（編號 #{position.id}）\n"
            f"保證金 **{margin:,}** 元，手續費 {fee:,} 元，部位 {margin * leverage:,} 元\n"
            f"股價{'跌' if side > 0 else '漲'}到約 **{money(position.liquidation_price)}** 元會強制平倉"
        )

    @app_commands.command(name="做多", description="用保證金開槓桿，股價上漲時獲利")
    @app_commands.rename(stock="股票", margin="保證金", leverage="槓桿")
    @app_commands.autocomplete(stock=stock_names)
    @app_commands.describe(margin=f"最多虧光這筆錢，另收 {FEE_PERCENT}% 手續費", leverage=f"1 到 {MAX_LEVERAGE} 倍，賭場股的上限較低")
    async def long(
        self, interaction: discord.Interaction, stock: str,
        margin: app_commands.Range[int, 1, MAX_MARGIN], leverage: app_commands.Range[int, 1, MAX_LEVERAGE],
    ):
        await self.open(interaction, stock, 1, margin, leverage)

    @app_commands.command(name="做空", description="股價下跌時獲利，可以開槓桿")
    @app_commands.rename(stock="股票", margin="保證金", leverage="槓桿")
    @app_commands.autocomplete(stock=stock_names)
    @app_commands.describe(margin=f"最多虧光這筆錢，另收 {FEE_PERCENT}% 手續費", leverage=f"1 到 {MAX_LEVERAGE} 倍，預設 1 倍，賭場股的上限較低")
    async def short(
        self, interaction: discord.Interaction, stock: str,
        margin: app_commands.Range[int, 1, MAX_MARGIN], leverage: app_commands.Range[int, 1, MAX_LEVERAGE] = 1,
    ):
        await self.open(interaction, stock, -1, margin, leverage)

    @app_commands.command(name="倉位", description="查看自己的做多與做空倉位")
    async def show_positions(self, interaction: discord.Interaction):
        prices = {s.stock_id: s.price for s in self.market.all(interaction.guild_id)}
        lines = []
        for p in self.market.positions(interaction.guild_id, interaction.user.id)[:20]:
            price = prices[p.stock_id]
            lines.append(
                f"`#{p.id}`　{self.market.title(p.stock_id)}　{p.title}　保證金 {p.margin:,} 元　損益 **{p.profit(price):+,}** 元\n"
                f"　　{money(p.entry)} → {money(price)} 元，約 {money(p.liquidation_price)} 元強制平倉"
            )
        embed = discord.Embed(title="⚖️ 我的倉位", description="\n".join(lines) or "目前沒有倉位。", color=COLOR)
        embed.set_footer(text=f"剩餘價值降到保證金的 {LIQUIDATE_PERCENT}% 時強制平倉，每 10 分鐘檢查")
        await interaction.response.send_message(embed=embed, ephemeral=True)

    @app_commands.command(name="平倉", description="結束做多或做空，結算損益")
    @app_commands.rename(number="編號")
    @app_commands.describe(number="`/股票 倉位` 顯示的編號")
    async def close_position(self, interaction: discord.Interaction, number: app_commands.Range[int, 1]):
        position, back, profit = self.market.close_position(
            interaction.guild_id, interaction.user.id, number, datetime.now(TAIPEI)
        )
        await interaction.response.send_message(
            f"⚖️ {interaction.user.mention} 平倉 {self.market.title(position.stock_id)} {position.title}，拿回 **{back:,}** 元（損益 {profit:+,}）"
        )

    @staticmethod
    def describe_order(order: Order) -> str:
        if order.amount:
            return f"📅 {'每週' if order.every == 7 else '每天'}買進 {order.amount:,} 元，下次 {order.next_day}"
        if order.buying:
            return f"🛒 {'漲到' if order.above else '跌到'} {money(order.price)} 元買進 {order.shares:,} 股"
        amount = f"{order.shares:,} 股" if order.shares else "全部持股"
        return f"{'🎯 漲到' if order.above else '🛑 跌到'} {money(order.price)} 元賣出{amount}"

    @app_commands.command(name="委託", description="查看自己的定期定額與到價買賣")
    async def show_orders(self, interaction: discord.Interaction):
        orders = self.market.orders(interaction.guild_id, interaction.user.id)
        text = "\n".join(f"`#{o.id}`　{self.market.title(o.stock_id)}　{self.describe_order(o)}" for o in orders) or "目前沒有委託。"
        await interaction.response.send_message(embed=discord.Embed(title="📋 我的委託", description=text, color=COLOR), ephemeral=True)

    @app_commands.command(name="取消委託", description="取消定期定額或到價買賣")
    @app_commands.rename(number="編號")
    @app_commands.describe(number="`/股票 委託` 顯示的編號")
    async def cancel_order(self, interaction: discord.Interaction, number: app_commands.Range[int, 1]):
        self.market.cancel(interaction.guild_id, interaction.user.id, number)
        await interaction.response.send_message(f"已取消委託 #{number}", ephemeral=True)

    @app_commands.command(name="下市", description="管理員：讓已經從清單移除的股票下市，以最後股價買回所有持股")
    @app_commands.rename(stock="股票")
    @app_commands.autocomplete(stock=stock_names)
    async def delist(self, interaction: discord.Interaction, stock: str):
        if not await self.admin_only(interaction):
            return
        found = self.market.find(interaction.guild_id, stock)
        owners = self.market.delist(found.stock_id)
        await interaction.response.send_message(f"🔕 {found.title} 已下市，以最後股價買回 {owners} 位股東的持股")


async def setup(bot):
    await bot.add_cog(Stocks(bot))
