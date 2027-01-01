import asyncio
import logging
from datetime import datetime

import discord
from discord import app_commands
from discord.ext import commands, tasks

from ..sentiment import SentimentModel
from ..stock_market import UPDATE_MINUTES, MarketError, MessageBox, StockMarket, is_open, money
from ..wallet import TAIPEI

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


@app_commands.guild_only()
class Stocks(commands.GroupCog, group_name="股票", group_description="買賣聊天頻道的股票"):
    def __init__(self, bot, model=None):
        self.bot = bot
        self.market = StockMarket(bot.wallet)
        self.model = model or SentimentModel(bot.config.sentiment_model)
        self.boxes: dict[int, MessageBox] = {}
        self.voice: dict[int, list[tuple[int, int]]] = {}
        self.tracked = {s.channel_id for s in self.market.all()}
        self.slot = self.slot_of(datetime.now(TAIPEI))

    @staticmethod
    def slot_of(now: datetime) -> int:
        return int(now.timestamp()) // (UPDATE_MINUTES * 60)

    async def cog_load(self):
        # 啟動時就載入，設定有誤可以立刻發現
        await asyncio.to_thread(self.model.load)
        self.tick.start()

    async def cog_unload(self):
        self.tick.cancel()

    async def cog_app_command_error(self, interaction: discord.Interaction, error):
        original = getattr(error, "original", error)
        if isinstance(original, MarketError):
            await interaction.response.send_message(str(original), ephemeral=True)

    @commands.Cog.listener()
    async def on_message(self, message: discord.Message):
        if message.channel.id in self.tracked and not message.author.bot and is_open(message.created_at):
            self.boxes.setdefault(message.channel.id, MessageBox()).add(message.author.id, message.content)

    @tasks.loop(seconds=60)
    async def tick(self):
        try:
            await self.step(datetime.now(TAIPEI))
        except Exception:
            log.exception("股價更新失敗")

    @tick.before_loop
    async def wait_ready(self):
        await self.bot.wait_until_ready()

    async def step(self, now: datetime) -> None:
        """每分鐘取樣語音人數；跨過 10 分鐘的整點時更新股價。"""
        slot = self.slot_of(now)
        if slot != self.slot:
            started, self.slot = self.slot, slot
            boxes, self.boxes = self.boxes, {}
            voice, self.voice = self.voice, {}
            begin = datetime.fromtimestamp(started * UPDATE_MINUTES * 60, TAIPEI)
            if is_open(begin):
                end = datetime.fromtimestamp((started + 1) * UPDATE_MINUTES * 60, TAIPEI)
                await self.update_prices(end, boxes, voice)
        if is_open(now):
            for stock in self.market.all():
                channel = self.bot.get_channel(stock.voice_id) if stock.voice_id else None
                if channel:
                    self.voice.setdefault(stock.channel_id, []).append(voice_counts(channel))

    async def update_prices(self, now: datetime, boxes: dict, voice: dict) -> None:
        for stock in self.market.all():
            box = boxes.get(stock.channel_id)
            counts = await asyncio.to_thread(self.model.count, list(box.texts) if box else [])
            samples = voice.get(stock.channel_id) or [(0, 0)]
            people, streams = (sum(column) / len(samples) for column in zip(*samples))
            try:
                self.market.update(stock.channel_id, now, counts, people, streams)
            except MarketError:
                continue  # 分析期間剛好被下市

    def name(self, channel_id: int) -> str:
        return f"<#{channel_id}>"

    async def admin_only(self, interaction: discord.Interaction) -> bool:
        if interaction.user.guild_permissions.manage_guild:
            return True
        await interaction.response.send_message("需要「管理伺服器」權限。", ephemeral=True)
        return False

    @app_commands.command(name="列表", description="查看所有股票的目前股價")
    async def show_all(self, interaction: discord.Interaction):
        stocks = self.market.all(interaction.guild_id)
        text = "\n".join(f"{self.name(s.channel_id)}　**{money(s.price)}** 元　{arrow(s.change)}" for s in stocks[:30])
        state = "🟢 開市中" if is_open(datetime.now(TAIPEI)) else "🔒 休市中（09:00 開市）"
        embed = discord.Embed(title="📈 股票市場", description=f"{state}\n\n{text or '還沒有頻道上市。'}", color=COLOR)
        embed.set_footer(text="每 10 分鐘更新｜每日漲跌停 50%｜紅漲綠跌")
        await interaction.response.send_message(embed=embed)

    @app_commands.command(name="走勢", description="查看股價走勢與最近一期的分析結果")
    @app_commands.rename(channel="頻道")
    async def trend(self, interaction: discord.Interaction, channel: discord.TextChannel):
        stock = self.market.get(channel.id)
        rows = self.market.history(channel.id)
        embed = discord.Embed(
            title=f"📈 #{channel.name}", description=f"# {money(stock.price)} 元\n今日 {arrow(stock.change)}", color=COLOR
        )
        if rows:
            prices = [row[1] for row in rows]
            _, _, good, bad, none, people, streams = rows[-1]
            embed.add_field(
                name="最近 5 小時", value=f"`{sparkline(prices)}`\n最高 {money(max(prices[-30:]))}｜最低 {money(min(prices[-30:]))}",
                inline=False,
            )
            embed.add_field(name="最近一期訊息", value=f"正面 {good}｜負面 {bad}｜無意義 {none}")
            if stock.voice_id:
                embed.add_field(name="語音", value=f"<#{stock.voice_id}> 平均 {people:.1f} 人，直播 {streams:.1f} 人")
        await interaction.response.send_message(embed=embed)

    @app_commands.command(name="買進", description="以目前股價買進")
    @app_commands.rename(channel="頻道", shares="股數")
    async def buy(
        self, interaction: discord.Interaction, channel: discord.TextChannel, shares: app_commands.Range[int, 1, MAX_SHARES]
    ):
        cost = self.market.buy(interaction.guild_id, interaction.user.id, channel.id, shares, datetime.now(TAIPEI))
        await interaction.response.send_message(f"🛒 {interaction.user.mention} 買進 {channel.mention} **{shares:,}** 股，花費 **{cost:,}** 元")

    @app_commands.command(name="賣出", description="以目前股價賣出")
    @app_commands.rename(channel="頻道", shares="股數")
    async def sell(
        self, interaction: discord.Interaction, channel: discord.TextChannel, shares: app_commands.Range[int, 1, MAX_SHARES]
    ):
        income, profit = self.market.sell(
            interaction.guild_id, interaction.user.id, channel.id, shares, datetime.now(TAIPEI)
        )
        await interaction.response.send_message(
            f"💵 {interaction.user.mention} 賣出 {channel.mention} **{shares:,}** 股，收入 **{income:,}** 元（損益 {profit:+,}）"
        )

    @app_commands.command(name="持股", description="查看自己的持股與損益")
    async def portfolio(self, interaction: discord.Interaction):
        rows = self.market.holdings(interaction.guild_id, interaction.user.id)
        lines, value, cost = [], 0, 0
        for channel, shares, paid, price in rows:
            worth = price * shares // 100
            value, cost = value + worth, cost + paid
            lines.append(f"{self.name(channel)}　{shares:,} 股　市值 {worth:,} 元（{worth - paid:+,}）")
        text = "\n".join(lines[:30]) + f"\n\n總市值 **{value:,}** 元，未實現損益 **{value - cost:+,}** 元" if lines else "目前沒有持股。"
        await interaction.response.send_message(embed=discord.Embed(title="💼 我的持股", description=text, color=COLOR), ephemeral=True)

    @app_commands.command(name="上市", description="管理員讓頻道上市，或更改對應的語音頻道")
    @app_commands.rename(channel="頻道", voice="語音頻道", price="上市價")
    @app_commands.describe(voice="不填則股價只受文字訊息影響", price="預設 100 元，已上市的股票不會改變股價")
    async def list_stock(
        self, interaction: discord.Interaction, channel: discord.TextChannel,
        voice: discord.VoiceChannel | None = None, price: app_commands.Range[int, 1, 100_000] = 100,
    ):
        if not await self.admin_only(interaction):
            return
        created = self.market.list_stock(
            interaction.guild_id, channel.id, voice.id if voice else None, price * 100, datetime.now(TAIPEI)
        )
        self.tracked.add(channel.id)
        linked = f"，對應語音頻道 {voice.mention}" if voice else ""
        if created:
            text = (
                f"🔔 {channel.mention} 以 **{price:,}** 元上市{linked}！\n"
                "機器人會分析這個頻道的文字訊息情緒來決定股價，只保存統計數量，不保存訊息內容。"
            )
        else:
            text = f"已更新 {channel.mention}{linked or '，不再對應語音頻道'}"
        await interaction.response.send_message(text)

    @app_commands.command(name="下市", description="管理員讓頻道下市，以目前股價買回所有持股")
    @app_commands.rename(channel="頻道")
    async def delist(self, interaction: discord.Interaction, channel: discord.TextChannel):
        if not await self.admin_only(interaction):
            return
        owners = self.market.delist(channel.id)
        self.tracked.discard(channel.id)
        await interaction.response.send_message(f"🔕 {channel.mention} 已下市，以最後股價買回 {owners} 位股東的持股")


async def setup(bot):
    await bot.add_cog(Stocks(bot))
