"""刮刮樂與彩票。"""

import json
import logging
from datetime import datetime

import discord
from discord import app_commands
from discord.ext import commands, tasks

from ..games import lottery, scratch
from ..stores import LotteryStore, ScratchStore, Settings
from ..wallet import TAIPEI, GameResult
from .casino import LOSE, PLAYING, WIN
from .party import listing

log = logging.getLogger(__name__)
MAX_TICKETS = 100
EditionChoice = [app_commands.Choice(name=f"{e.name}（{e.price:,} 元）", value=e.name) for e in scratch.EDITIONS.values()]
LotteryChoice = [app_commands.Choice(name=name, value=name) for name in lottery.LOTTERIES]


class ScratchView(discord.ui.View):
    """購買時已經派彩，這裡只負責刮開的畫面。"""

    def __init__(self, interaction: discord.Interaction, edition: scratch.Edition, prize: int, balance: int):
        super().__init__(timeout=120)
        self.latest = interaction
        self.user_id = interaction.user.id
        self.edition, self.prize, self.balance = edition, prize, balance
        self.card = scratch.make_card(edition, prize)
        self.hidden = set(range(len(self.card.cells)))
        for i in range(len(self.card.cells)):
            button = discord.ui.Button(label="▒▒▒", row=i // 3)
            button.callback = self.make_callback(i)
            self.add_item(button)
        everything = discord.ui.Button(label="全部刮開", style=discord.ButtonStyle.primary, row=3)
        everything.callback = self.make_callback(None)
        self.add_item(everything)

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.user.id != self.user_id:
            await interaction.response.send_message("這不是你的刮刮樂。", ephemeral=True)
            return False
        self.latest = interaction
        return True

    def embed(self) -> discord.Embed:
        embed = discord.Embed(title=f"🎟️ {self.edition.name}", description=self.card.header, color=PLAYING)
        if not self.hidden:
            result = f"🎉 中獎 **{self.prize:,}** 元！" if self.prize else "沒有中獎"
            embed.description += f"\n\n{result}"
            embed.color = WIN if self.prize >= self.edition.price else LOSE
            embed.set_footer(text=f"售價 {self.edition.price:,}｜餘額 {self.balance:,}")
        return embed

    def reveal(self, cell: int | None) -> None:
        for i in list(self.hidden) if cell is None else [cell]:
            self.hidden.discard(i)
            self.children[i].label = self.card.cells[i]
            self.children[i].disabled = True
        if not self.hidden:
            self.children[-1].disabled = True
            self.stop()

    def make_callback(self, cell: int | None):
        async def callback(interaction: discord.Interaction):
            self.reveal(cell)
            await interaction.response.edit_message(embed=self.embed(), view=self)

        return callback

    async def on_timeout(self):
        self.reveal(None)
        try:
            await self.latest.edit_original_response(embed=self.embed(), view=self)
        except discord.HTTPException:
            log.warning("無法更新刮刮樂訊息，獎金已入帳")


def show_numbers(game: lottery.Lottery, numbers: list[int], special: int) -> str:
    text = " ".join(f"{n:02d}" for n in numbers)
    return f"{text} ＋ {special:02d}" if special else text


@app_commands.guild_only()
class Tickets(commands.Cog):
    def __init__(self, bot):
        self.bot = bot
        self.wallet = bot.wallet
        self.scratch = ScratchStore(bot.wallet)
        self.lottery = LotteryStore(bot.wallet)
        self.settings = Settings(bot.wallet)

    async def cog_load(self):
        self.draw_loop.start()

    async def cog_unload(self):
        self.draw_loop.cancel()

    scratch_group = app_commands.Group(name="刮刮樂", description="購買刮刮樂與查看剩餘大獎")

    @scratch_group.command(name="購買", description="買一張刮刮樂，逐格刮開")
    @app_commands.rename(name="款式")
    @app_commands.choices(name=EditionChoice)
    async def buy_scratch(self, interaction: discord.Interaction, name: str):
        edition = scratch.EDITIONS[name]
        guild, user = interaction.guild_id, interaction.user.id
        prize = self.scratch.buy(guild, user, edition)
        self.scratch.wallet.report(GameResult(interaction.channel_id, user, "刮刮樂", edition.price, prize))
        view = ScratchView(interaction, edition, prize, self.wallet.balance(guild, user))
        await interaction.response.send_message(embed=view.embed(), view=view)

    @scratch_group.command(name="資訊", description="查看各款刮刮樂的中獎率與剩餘大獎")
    async def scratch_info(self, interaction: discord.Interaction):
        embed = discord.Embed(
            title="🎟️ 刮刮樂", description="總中獎率包含獎金等於或低於售價的獎項，中獎不一定賺錢。", color=PLAYING
        )
        for e in scratch.EDITIONS.values():
            stock = self.scratch.stock(interaction.guild_id, e)
            embed.add_field(
                name=f"{e.name}｜{e.price:,} 元",
                value=f"玩法：{e.style}\n頭獎 {e.top:,} 元，剩 {stock[e.top]} 張\n"
                f"總中獎率 {e.win_rate:.0%}\n剩餘 {sum(stock.values()):,} / {e.tickets:,} 張",
            )
        await interaction.response.send_message(embed=embed)

    group = app_commands.Group(name="彩票", description="威力彩、大樂透與今彩539")

    @group.command(name="購買", description="購買彩票，不填號碼則由電腦選號")
    @app_commands.rename(name="彩種", count="注數", text="號碼")
    @app_commands.describe(
        count="最多 100 注，自行選號時為同一組號碼的注數",
        text="用空格分開，例如 3 8 15 21 30 36；威力彩最後再加第二區號碼",
    )
    @app_commands.choices(name=LotteryChoice)
    async def buy_lottery(
        self, interaction: discord.Interaction, name: str,
        count: app_commands.Range[int, 1, MAX_TICKETS] = 1, text: app_commands.Range[str, 1, 60] | None = None,
    ):
        game = lottery.LOTTERIES[name]
        try:
            picks = [lottery.parse(game, text)] * count if text else [lottery.quick_pick(game) for _ in range(count)]
        except ValueError as error:
            await interaction.response.send_message(str(error), ephemeral=True)
            return
        date = self.lottery.buy(interaction.guild_id, interaction.user.id, game, picks, datetime.now(TAIPEI))
        lines = [f"`{show_numbers(game, *pick)}`" for pick in (picks[:1] if text else picks)]
        when = int(lottery.draw_moment(date).timestamp())
        embed = discord.Embed(
            title=f"🎫 {name} × {count} 注", description=f"{listing(lines)}\n\n<t:{when}:F> 開獎", color=PLAYING
        )
        balance = self.wallet.balance(interaction.guild_id, interaction.user.id)
        embed.set_footer(text=f"花費 {game.price * count:,}｜餘額 {balance:,}")
        await interaction.response.send_message(embed=embed)

    @group.command(name="我的", description="查看最近購買的彩票與中獎結果")
    async def my_tickets(self, interaction: discord.Interaction):
        lines = []
        for name, date, numbers, special, tier, prize in self.lottery.mine(interaction.guild_id, interaction.user.id):
            state = "等待開獎" if prize is None else f"🎉 {tier} {prize:,} 元" if tier else "未中獎"
            lines.append(f"{date} {name} `{show_numbers(lottery.LOTTERIES[name], json.loads(numbers), special)}` {state}")
        embed = discord.Embed(title="🎫 我的彩票", description="\n".join(lines) or "還沒有買過彩票。", color=PLAYING)
        await interaction.response.send_message(embed=embed, ephemeral=True)

    @group.command(name="開獎結果", description="查看最近幾期號碼與累積獎池")
    @app_commands.rename(name="彩種")
    @app_commands.choices(name=LotteryChoice)
    async def results(self, interaction: discord.Interaction, name: str):
        game = lottery.LOTTERIES[name]
        rows = self.lottery.history(interaction.guild_id, name)
        text = "\n".join(f"{d} `{show_numbers(game, json.loads(n), s)}`" for d, n, s in rows) or "還沒有開過獎。"
        if game.shares:
            pools = self.lottery.pools(interaction.guild_id, name)
            text += "\n\n**累積獎池**\n" + "\n".join(f"{t}：{pools.get(t, 0):,} 元" for t in game.shares)
        await interaction.response.send_message(embed=discord.Embed(title=f"🎫 {name}", description=text, color=PLAYING))

    @group.command(name="設定頻道", description="管理員設定公開開獎的頻道")
    @app_commands.rename(channel="頻道")
    async def set_channel(self, interaction: discord.Interaction, channel: discord.TextChannel):
        if not interaction.user.guild_permissions.manage_guild:
            await interaction.response.send_message("需要「管理伺服器」權限。", ephemeral=True)
            return
        self.settings.set(interaction.guild_id, "lottery_channel", str(channel.id))
        await interaction.response.send_message(f"之後會在 {channel.mention} 公開開獎。")

    @tasks.loop(seconds=30)
    async def draw_loop(self):
        for guild, name, date in self.lottery.due(datetime.now(TAIPEI)):
            try:
                await self.announce(guild, name, date, self.lottery.draw(guild, name, date))
            except Exception:
                log.exception("%s %s 開獎失敗", name, date)

    @draw_loop.before_loop
    async def wait_ready(self):
        await self.bot.wait_until_ready()

    async def announce(self, guild: int, name: str, date: str, result) -> None:
        numbers, special, winners = result
        channel_id = self.settings.get(guild, "lottery_channel")
        channel = self.bot.get_channel(int(channel_id)) if channel_id else None
        if channel is None:
            return
        lines = [f"<@{u}> {tier}　**{prize:,}** 元" for u, tier, prize in sorted(winners, key=lambda w: -w[2])]
        embed = discord.Embed(
            title=f"🎊 {name} {date} 開獎",
            description=f"# {show_numbers(lottery.LOTTERIES[name], numbers, special)}\n{listing(lines) or '本期無人中獎'}",
            color=WIN,
        )
        try:
            await channel.send(embed=embed)
        except discord.HTTPException:
            log.warning("無法在開獎頻道發送訊息")


async def setup(bot):
    await bot.add_cog(Tickets(bot))
