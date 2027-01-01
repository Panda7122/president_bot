import asyncio
from typing import Literal

import discord
from discord import app_commands
from discord.ext import commands

from ..cards import Card, Cards, draw_sheet
from ..catalog import catalog
from ..wallet import UserError
from .boards import admin_only, whisper
from .casino import LOSE, PLAYING, WIN, image_file

PAGE = 20


def title(card: Card) -> str:
    return f"{card.rarity.emoji} {card.rarity.name}　{card.emoji} **{card.name}**"


def color(card: Card) -> int:
    return int(card.rarity.color[1:], 16)


class Album(discord.ui.View):
    """圖鑑，一頁 20 張。"""

    def __init__(self, cards: Cards, guild: int, member: discord.Member, viewer: int):
        super().__init__(timeout=300)
        self.cards, self.guild, self.member, self.viewer = cards, guild, member, viewer
        order = list(cards.catalog.rarities)
        self.all = sorted(cards.catalog.cards.values(), key=lambda c: -order.index(c.rarity.name))
        self.page, self.pages = 0, -(-len(self.all) // PAGE)
        if self.pages == 1:
            self.clear_items()

    def embed(self) -> discord.Embed:
        owned = self.cards.owned(self.guild, self.member.id)
        lines = []
        for card in self.all[self.page * PAGE : (self.page + 1) * PAGE]:
            n = owned.get(card.id)
            lines.append(title(card) + (f" ×{n}" if n > 1 else "") if n else f"{card.rarity.emoji} {card.rarity.name}　▫️ {card.name}（未取得）")
        embed = discord.Embed(
            title=f"📖 {self.member.display_name} 的圖鑑", color=PLAYING,
            description=f"蒐集進度 **{len(owned)} / {len(self.all)}**（{len(owned) / len(self.all):.0%}）\n\n" + "\n".join(lines),
        )
        return embed.set_footer(text=f"第 {self.page + 1} / {self.pages} 頁")

    async def turn(self, interaction: discord.Interaction, step: int) -> None:
        if interaction.user.id != self.viewer:
            await whisper(interaction, "用 `/卡牌 圖鑑` 打開自己的。")
            return
        self.page = (self.page + step) % self.pages
        await interaction.response.edit_message(embed=self.embed(), view=self)

    @discord.ui.button(label="上一頁", emoji="◀️")
    async def back(self, interaction: discord.Interaction, _):
        await self.turn(interaction, -1)

    @discord.ui.button(label="下一頁", emoji="▶️")
    async def forward(self, interaction: discord.Interaction, _):
        await self.turn(interaction, 1)


class TradeOffer(discord.ui.View):
    def __init__(self, cards: Cards, interaction: discord.Interaction, other: int, mine: Card, theirs: Card):
        super().__init__(timeout=180)
        self.cards, self.origin = cards, interaction
        self.a, self.b, self.mine, self.theirs = interaction.user.id, other, mine, theirs

    def embed(self, text: str = "", shade: int = PLAYING) -> discord.Embed:
        description = f"<@{self.a}> 的 {title(self.mine)}\n⇅\n<@{self.b}> 的 {title(self.theirs)}"
        return discord.Embed(title="🔄 交換卡牌", description=f"{description}\n\n{text or f'等待 <@{self.b}> 回應，3 分鐘內有效'}", color=shade)

    async def finish(self, interaction: discord.Interaction, text: str, shade: int) -> None:
        self.stop()
        await interaction.response.edit_message(content=None, embed=self.embed(text, shade), view=None)

    @discord.ui.button(label="接受", style=discord.ButtonStyle.success)
    async def accept(self, interaction: discord.Interaction, _):
        if interaction.user.id != self.b:
            await whisper(interaction, "只有對方可以接受。")
            return
        try:
            self.cards.trade(interaction.guild_id, self.a, self.mine, self.b, self.theirs)
        except UserError as error:
            await self.finish(interaction, f"交換失敗：{error}", LOSE)
            return
        await self.finish(interaction, "✅ 交換完成", WIN)

    @discord.ui.button(label="拒絕／取消", style=discord.ButtonStyle.secondary)
    async def decline(self, interaction: discord.Interaction, _):
        if interaction.user.id not in (self.a, self.b):
            await whisper(interaction, "只有交換的兩個人可以取消。")
            return
        await self.finish(interaction, f"<@{interaction.user.id}> 取消了交換", LOSE)

    async def on_timeout(self) -> None:
        try:
            await self.origin.edit_original_response(content=None, embed=self.embed("沒有回應，交換已取消", LOSE), view=None)
        except discord.HTTPException:
            pass


@app_commands.guild_only()
class CardCog(commands.GroupCog, group_name="卡牌", group_description="抽卡、蒐集與交換"):
    def __init__(self, bot):
        self.bot, self.cards = bot, Cards(bot.wallet, catalog())

    async def card_names(self, interaction: discord.Interaction, current: str) -> list[app_commands.Choice[str]]:
        found = [c for c in self.cards.catalog.cards.values() if current.strip().lower() in c.name.lower()]
        return [app_commands.Choice(name=f"{c.rarity.name} {c.name}", value=c.id) for c in found[:25]]

    @app_commands.command(name="抽卡", description=f"單抽或十連抽，每張 {catalog().draw_price:,} 元")
    @app_commands.rename(count="張數")
    @app_commands.describe(count="預設抽 1 張")
    async def draw(self, interaction: discord.Interaction, count: Literal[1, 10] = 1):
        got = self.cards.draw(interaction.guild_id, interaction.user.id, count)
        await interaction.response.defer()
        cards = [card for card, _ in got]
        sheet = await asyncio.to_thread(draw_sheet, cards)
        order = list(self.cards.catalog.rarities)
        best = max(cards, key=lambda c: order.index(c.rarity.name))
        lines = [title(card) + ("　🆕" if new else "") for card, new in got]
        if count == 1 and cards[0].text:
            lines.append(f"*{discord.utils.escape_markdown(cards[0].text)}*")
        embed = discord.Embed(title=f"🎴 {interaction.user.display_name} 抽到了", description="\n".join(lines), color=color(best))
        owned = len(self.cards.owned(interaction.guild_id, interaction.user.id))
        balance = self.cards.wallet.balance(interaction.guild_id, interaction.user.id)
        chances = "｜".join(f"{name} {chance:.3g}%" for name, chance in ((n, c * 100) for n, c in self.cards.chances()))
        embed.set_footer(text=f"圖鑑 {owned} / {len(self.cards.catalog.cards)}｜餘額 {balance:,}\n機率 {chances}")
        embed.set_image(url="attachment://cards.png")
        await interaction.followup.send(embed=embed, file=image_file(sheet, "cards.png"))

    @app_commands.command(name="圖鑑", description="查看蒐集進度")
    @app_commands.rename(member="成員")
    @app_commands.describe(member="不填則查看自己的")
    async def album(self, interaction: discord.Interaction, member: discord.Member | None = None):
        view = Album(self.cards, interaction.guild_id, member or interaction.user, interaction.user.id)
        await interaction.response.send_message(embed=view.embed(), view=view)

    @app_commands.command(name="查看", description="查看自己擁有的卡牌")
    @app_commands.rename(card="卡牌")
    @app_commands.autocomplete(card=card_names)
    async def view(self, interaction: discord.Interaction, card: str):
        found = self.cards.find(card)
        n = self.cards.owned(interaction.guild_id, interaction.user.id).get(found.id)
        if not n:
            await interaction.response.send_message(f"你還沒有「{found.name}」。", ephemeral=True)
            return
        embed = discord.Embed(description=f"{title(found)}\n{discord.utils.escape_markdown(found.text)}\n\n擁有 {n} 張", color=color(found))
        files = []
        if found.image:
            files = [discord.File(found.image, f"card{found.image.suffix.lower()}")]
            embed.set_image(url=f"attachment://{files[0].filename}")
        await interaction.response.send_message(embed=embed, files=files)

    @app_commands.command(name="分解", description="把重複的卡牌換成錢，每種保留一張")
    @app_commands.rename(card="卡牌")
    @app_commands.describe(card="不填則分解所有重複的卡牌")
    @app_commands.autocomplete(card=card_names)
    async def recycle(self, interaction: discord.Interaction, card: str | None = None):
        n, money = self.cards.recycle(interaction.guild_id, interaction.user.id, self.cards.find(card) if card else None)
        await interaction.response.send_message(f"♻️ {interaction.user.mention} 分解了 {n} 張卡牌，換回 **{money:,}** 元")

    @app_commands.command(name="交換", description="用自己的一張卡牌換其他成員的一張")
    @app_commands.rename(member="成員", mine="我的卡牌", theirs="對方的卡牌")
    @app_commands.autocomplete(mine=card_names, theirs=card_names)
    async def trade(self, interaction: discord.Interaction, member: discord.Member, mine: str, theirs: str):
        if member.bot or member.id == interaction.user.id:
            await interaction.response.send_message("請選擇其他成員。", ephemeral=True)
            return
        give, want = self.cards.find(mine), self.cards.find(theirs)
        self.cards.check_trade(interaction.guild_id, interaction.user.id, give, member.id, want)
        offer = TradeOffer(self.cards, interaction, member.id, give, want)
        await interaction.response.send_message(
            member.mention, embed=offer.embed(), view=offer, allowed_mentions=discord.AllowedMentions(users=[member])
        )

    @app_commands.command(name="掉落", description="管理員：在這個頻道立刻掉落一張卡牌")
    async def drop(self, interaction: discord.Interaction):
        if await admin_only(interaction):
            await interaction.response.defer(ephemeral=True)
            await self.bot.get_cog("LobbyCog").drop_card(interaction.guild_id, interaction.channel)
            await interaction.followup.send("已掉落卡牌", ephemeral=True)


async def setup(bot):
    await bot.add_cog(CardCog(bot))
