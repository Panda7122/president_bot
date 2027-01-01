import asyncio
import logging
from datetime import datetime
from typing import Literal

import discord
from discord import app_commands
from discord.ext import commands, tasks

from ..sentiment import SentimentModel
from ..stock_market import LIQUIDATE_PERCENT, MAX_LEVERAGE, MAX_MARGIN, UPDATE_MINUTES, MarketError, MessageBox, Notice, Order, StockMarket, is_open, money
from ..wallet import FEE_PERCENT, TAIPEI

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
        await self.notify(self.market.run_plans(now))
        if is_open(now):
            for stock in self.market.all():
                channel = self.bot.get_channel(stock.voice_id) if stock.voice_id else None
                if channel:
                    self.voice.setdefault(stock.channel_id, []).append(voice_counts(channel))

    async def update_prices(self, now: datetime, boxes: dict, voice: dict) -> None:
        for stock in self.market.all():
            box = boxes.get(stock.channel_id)
            users = list(box.users.values()) if box else []
            kinds = iter(await asyncio.to_thread(self.model.classify, [text for texts in users for text in texts]))
            chat = [[next(kinds) for _ in texts] for texts in users]
            samples = voice.get(stock.channel_id) or [(0, 0)]
            people, streams = (sum(column) / len(samples) for column in zip(*samples))
            try:
                self.market.update(stock.channel_id, now, chat, people, streams)
                notices = self.market.run_liquidations(stock.channel_id) + self.market.run_targets(stock.channel_id)
            except MarketError:
                continue  # 分析期間剛好被下市
            await self.notify(notices)

    async def notify(self, notices: list[Notice]) -> None:
        """私訊委託結果。對方關閉私訊時就算了，仍可從持股與委託查看。"""
        for notice in notices:
            try:
                user = self.bot.get_user(notice.user_id) or await self.bot.fetch_user(notice.user_id)
                await user.send(f"{self.name(notice.channel_id)}　{notice.text}")
            except discord.HTTPException:
                log.info("無法私訊委託結果")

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
            _, _, good, bad, none, chatters, people, streams = rows[-1]
            embed.add_field(
                name="最近 5 小時", value=f"`{sparkline(prices)}`\n最高 {money(max(prices[-30:]))}｜最低 {money(min(prices[-30:]))}",
                inline=False,
            )
            embed.add_field(name="最近一期訊息", value=f"正面 {good}｜負面 {bad}｜無意義 {none}\n{chatters} 人聊天")
            if stock.voice_id:
                embed.add_field(name="語音", value=f"<#{stock.voice_id}> 平均 {people:.1f} 人，直播 {streams:.1f} 人")
        await interaction.response.send_message(embed=embed)

    @app_commands.command(name="買進", description=f"以目前股價買進，另收 {FEE_PERCENT}% 手續費")
    @app_commands.rename(channel="頻道", shares="股數")
    async def buy(
        self, interaction: discord.Interaction, channel: discord.TextChannel, shares: app_commands.Range[int, 1, MAX_SHARES]
    ):
        cost, fee = self.market.buy(interaction.guild_id, interaction.user.id, channel.id, shares, datetime.now(TAIPEI))
        await interaction.response.send_message(f"🛒 {interaction.user.mention} 買進 {channel.mention} **{shares:,}** 股，花費 **{cost:,}** 元（含手續費 {fee:,} 元）")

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

    @app_commands.command(name="定期定額", description="每天或每週 09:00 開市時，自動用固定金額買進")
    @app_commands.rename(channel="頻道", amount="金額", every="週期")
    @app_commands.describe(amount=f"每次最多花多少錢，已包含 {FEE_PERCENT}% 手續費", every="預設每天")
    async def plan(
        self, interaction: discord.Interaction, channel: discord.TextChannel,
        amount: app_commands.Range[int, 1, 10_000_000], every: Literal["每天", "每週"] = "每天",
    ):
        first = self.market.add_plan(
            interaction.guild_id, interaction.user.id, channel.id, amount, 7 if every == "每週" else 1, datetime.now(TAIPEI)
        )
        await interaction.response.send_message(
            f"📅 已設定{every}用 **{amount:,}** 元買進 {channel.mention}，第一次是 {first} 09:00。結果會私訊你。", ephemeral=True
        )

    @app_commands.command(name="到價賣出", description="股價漲到或跌到目標價時自動賣出")
    @app_commands.rename(channel="頻道", price="目標價", shares="股數")
    @app_commands.describe(price="高於現價是停利，低於現價是停損", shares="不填則全部賣出")
    async def target(
        self, interaction: discord.Interaction, channel: discord.TextChannel, price: app_commands.Range[float, 1, 100_000_000],
        shares: app_commands.Range[int, 1, MAX_SHARES] | None = None,
    ):
        cents = round(price * 100)
        above = self.market.add_target(interaction.guild_id, interaction.user.id, channel.id, cents, shares)
        amount = f"{shares:,} 股" if shares else "全部持股"
        await interaction.response.send_message(
            f"{'🎯 停利' if above else '🛑 停損'}：{channel.mention} {'漲到' if above else '跌到'} **{money(cents)}** 元時賣出{amount}。"
            "會以到價當下的股價成交，結果會私訊你。", ephemeral=True,
        )

    @app_commands.command(name="到價買進", description="股價漲到或跌到目標價時自動買進")
    @app_commands.rename(channel="頻道", price="目標價", shares="股數")
    @app_commands.describe(price="低於現價是等便宜再買，高於現價是等突破再買", shares="到價時餘額不足會取消委託，不會先扣款")
    async def buy_target(
        self, interaction: discord.Interaction, channel: discord.TextChannel, price: app_commands.Range[float, 1, 100_000_000],
        shares: app_commands.Range[int, 1, MAX_SHARES],
    ):
        cents = round(price * 100)
        above = self.market.add_target(interaction.guild_id, interaction.user.id, channel.id, cents, shares, buying=True)
        await interaction.response.send_message(
            f"🛒 {channel.mention} {'漲到' if above else '跌到'} **{money(cents)}** 元時買進 {shares:,} 股，另收 {FEE_PERCENT}% 手續費。"
            "現在不會扣款，會以到價當下的股價成交，結果會私訊你。", ephemeral=True,
        )

    # ---------- 槓桿 ----------
    async def open(self, interaction: discord.Interaction, channel, side: int, margin: int, leverage: int) -> None:
        position, fee = self.market.open_position(
            interaction.guild_id, interaction.user.id, channel.id, side, margin, leverage, datetime.now(TAIPEI)
        )
        await interaction.response.send_message(
            f"{position.title}：{interaction.user.mention} 以 **{money(position.entry)}** 元開倉 {channel.mention}（編號 #{position.id}）\n"
            f"保證金 **{margin:,}** 元，手續費 {fee:,} 元，部位 {margin * leverage:,} 元\n"
            f"股價{'跌' if side > 0 else '漲'}到約 **{money(position.liquidation_price)}** 元會強制平倉"
        )

    @app_commands.command(name="做多", description="用保證金開槓桿，股價上漲時獲利")
    @app_commands.rename(channel="頻道", margin="保證金", leverage="槓桿")
    @app_commands.describe(margin=f"最多虧光這筆錢，另收 {FEE_PERCENT}% 手續費", leverage=f"1 到 {MAX_LEVERAGE} 倍")
    async def long(
        self, interaction: discord.Interaction, channel: discord.TextChannel,
        margin: app_commands.Range[int, 1, MAX_MARGIN], leverage: app_commands.Range[int, 1, MAX_LEVERAGE],
    ):
        await self.open(interaction, channel, 1, margin, leverage)

    @app_commands.command(name="做空", description="股價下跌時獲利，可以開槓桿")
    @app_commands.rename(channel="頻道", margin="保證金", leverage="槓桿")
    @app_commands.describe(margin=f"最多虧光這筆錢，另收 {FEE_PERCENT}% 手續費", leverage=f"1 到 {MAX_LEVERAGE} 倍，預設 1 倍")
    async def short(
        self, interaction: discord.Interaction, channel: discord.TextChannel,
        margin: app_commands.Range[int, 1, MAX_MARGIN], leverage: app_commands.Range[int, 1, MAX_LEVERAGE] = 1,
    ):
        await self.open(interaction, channel, -1, margin, leverage)

    @app_commands.command(name="倉位", description="查看自己的做多與做空倉位")
    async def show_positions(self, interaction: discord.Interaction):
        prices = {s.channel_id: s.price for s in self.market.all(interaction.guild_id)}
        lines = []
        for p in self.market.positions(interaction.guild_id, interaction.user.id)[:20]:
            price = prices[p.channel_id]
            lines.append(
                f"`#{p.id}`　{self.name(p.channel_id)}　{p.title}　保證金 {p.margin:,} 元　損益 **{p.profit(price):+,}** 元\n"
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
            f"⚖️ {interaction.user.mention} 平倉 {self.name(position.channel_id)} {position.title}，拿回 **{back:,}** 元（損益 {profit:+,}）"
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
        text = "\n".join(f"`#{o.id}`　{self.name(o.channel_id)}　{self.describe_order(o)}" for o in orders) or "目前沒有委託。"
        await interaction.response.send_message(embed=discord.Embed(title="📋 我的委託", description=text, color=COLOR), ephemeral=True)

    @app_commands.command(name="取消委託", description="取消定期定額或到價買賣")
    @app_commands.rename(number="編號")
    @app_commands.describe(number="`/股票 委託` 顯示的編號")
    async def cancel_order(self, interaction: discord.Interaction, number: app_commands.Range[int, 1]):
        self.market.cancel(interaction.guild_id, interaction.user.id, number)
        await interaction.response.send_message(f"已取消委託 #{number}", ephemeral=True)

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
