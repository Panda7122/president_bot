"""農場與城市建設。資料都存在資料庫，重新啟動不受影響。"""

import logging
import time

import discord
from discord import app_commands
from discord.ext import commands

from .. import town
from ..wallet import InsufficientFunds
from .boards import whisper
from .casino import PLAYING

log = logging.getLogger(__name__)
Style = discord.ButtonStyle
MAX_DONATION = 10_000_000


class Panel(discord.ui.View):
    """操作後更新同一則訊息，並顯示這次的結果。"""

    def __init__(self, cog: "TownCog", interaction: discord.Interaction):
        super().__init__(timeout=300)
        self.town = cog.town
        self.wallet = cog.wallet
        self.latest = interaction
        self.guild = interaction.guild_id
        self.note = ""

    def embed(self) -> discord.Embed:
        raise NotImplementedError

    def build(self) -> None:
        raise NotImplementedError

    async def perform(self, interaction: discord.Interaction, action) -> None:
        """action 回傳結果文字。"""
        try:
            self.note = action()
        except (town.TownError, InsufficientFunds) as error:
            await whisper(interaction, str(error))
            return
        await self.show(interaction)

    async def show(self, interaction: discord.Interaction) -> None:
        self.latest = interaction
        self.build()
        await interaction.response.edit_message(embed=self.embed(), view=self)

    def button(self, label: str, style: Style, emoji: str, callback, row: int) -> None:
        item = discord.ui.Button(label=label, style=style, emoji=emoji, row=row)
        item.callback = callback
        self.add_item(item)

    async def on_timeout(self) -> None:
        try:
            await self.latest.edit_original_response(view=None)
        except discord.HTTPException:
            log.debug("面板逾時後無法更新")


def farm_embed(name: str, farm: town.FarmState, note: str, balance: int | None = None) -> discord.Embed:
    now = time.time()
    rows = []
    for i in range(farm.plots):
        plot = farm.planted.get(i)
        if plot is None:
            rows.append(f"`{i + 1:>2}` 🟫 空地")
        elif plot.ready_at <= now:
            rows.append(f"`{i + 1:>2}` {plot.crop.emoji} {plot.crop.name}　✅ 可以收成")
        else:
            rows.append(f"`{i + 1:>2}` 🌱 {plot.crop.name}　<t:{plot.ready_at}:R> 成熟{'　💧' if plot.watered else ''}")
    level = farm.level
    progress = f"Lv.{level}｜經驗 {farm.exp:,} / {town.level_exp(level + 1):,}"
    embed = discord.Embed(
        title=f"🚜 {name} 的農場", description=f"{progress}\n\n" + "\n".join(rows) + (f"\n\n{note}" if note else ""), color=0x2ECC71
    )
    if balance is not None:
        embed.set_footer(text=f"餘額 {balance:,}")
    return embed


class FarmPanel(Panel):
    def __init__(self, cog, interaction):
        super().__init__(cog, interaction)
        self.user = interaction.user.id
        self.name = interaction.user.display_name
        self.crop = "小白菜"
        self.build()

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.user.id == self.user:
            return True
        await whisper(interaction, "這是別人的農場，用 `/農場` 打開自己的。")
        return False

    def embed(self):
        return farm_embed(self.name, self.town.farm(self.guild, self.user), self.note, self.wallet.balance(self.guild, self.user))

    def build(self):
        self.clear_items()
        farm = self.town.farm(self.guild, self.user)
        select = discord.ui.Select(
            placeholder="選擇要種的作物", row=0,
            options=[
                discord.SelectOption(
                    label=c.name + ("" if farm.level >= c.level else f"（需要 {c.level} 級）"), value=c.name, emoji=c.emoji,
                    description=f"種子 {c.cost} 元，售價 {c.price} 元，{town_time(c.minutes)}成熟", default=c.name == self.crop,
                )
                for c in town.CROPS.values()
            ],
        )

        async def choose(interaction: discord.Interaction):
            self.crop, self.note = select.values[0], ""
            await self.show(interaction)

        select.callback = choose
        self.add_item(select)
        self.button("種一格", Style.primary, "🌱", lambda i: self.plant(i, 1), 1)
        self.button("種滿", Style.primary, "🌾", lambda i: self.plant(i, town.MAX_PLOTS), 1)
        self.button("澆水", Style.secondary, "💧", self.water, 1)
        self.button("收成", Style.success, "🧺", self.harvest, 1)
        if farm.plots < town.MAX_PLOTS:
            self.button(f"擴建（{town.plot_price(farm.plots):,} 元）", Style.secondary, "🔨", self.expand, 2)

    async def plant(self, interaction: discord.Interaction, count: int):
        def action():
            n = self.town.plant(self.guild, self.user, self.crop, count, int(time.time()))
            return f"🌱 種下 {n} 格{self.crop}，花費 {n * town.CROPS[self.crop].cost:,} 元"

        await self.perform(interaction, action)

    async def water(self, interaction: discord.Interaction):
        await self.perform(
            interaction, lambda: f"💧 澆了 {self.town.water(self.guild, self.user, int(time.time()))} 格，成長時間縮短 20%"
        )

    async def harvest(self, interaction: discord.Interaction):
        def action():
            n, income, exp, leveled = self.town.harvest(self.guild, self.user, int(time.time()))
            return f"🧺 收成 {n} 格，賣出 **{income:,}** 元，經驗 +{exp}" + ("\n🎉 農場升級了！" if leveled else "")

        await self.perform(interaction, action)

    async def expand(self, interaction: discord.Interaction):
        await self.perform(interaction, lambda: f"🔨 擴建完成，花費 {self.town.expand(self.guild, self.user):,} 元")


def town_time(minutes: int) -> str:
    return f"{minutes} 分鐘" if minutes < 60 else f"{minutes // 60} 小時"


class DonateModal(discord.ui.Modal):
    amount = discord.ui.TextInput(label="金額", placeholder="超過所需的部分不會扣款", max_length=8)

    def __init__(self, panel: "CityPanel"):
        super().__init__(title=f"捐款給{panel.target}")
        self.panel, self.target = panel, panel.target

    async def on_submit(self, interaction: discord.Interaction):
        text = self.amount.value.replace(",", "").strip()
        if not text.isdecimal() or not 1 <= int(text) <= MAX_DONATION:
            await whisper(interaction, "請輸入正整數。")
            return

        def action():
            paid, leveled = self.panel.town.donate(interaction.guild_id, interaction.user.id, self.target, int(text))
            return f"💰 {interaction.user.mention} 捐了 **{paid:,}** 元給{self.target}" + self.panel.celebrate(self.target, leveled)

        await self.panel.perform(interaction, action)


class CityPanel(Panel):
    """任何人都能操作，大家一起把同一座城市蓋起來。"""

    def __init__(self, cog, interaction):
        super().__init__(cog, interaction)
        self.target = town.HALL
        self.build()

    def celebrate(self, name: str, leveled: bool) -> str:
        return f"\n🎉 **{name}升到 {self.town.building(self.guild, name).level} 級了！**" if leveled else ""

    def embed(self):
        rows = []
        for name, b in town.BUILDINGS.items():
            state = self.town.building(self.guild, name)
            effect = b.effect.format(n=state.bonus) if state.level else "尚未興建"
            line = f"{'▶️ ' if name == self.target else ''}{b.emoji} **{name}** Lv.{state.level}　{effect}"
            if name == self.target:
                if state.level >= town.MAX_LEVEL:
                    line += "\n　已達最高等級"
                else:
                    money, materials = town.building_cost(state.level)
                    line += f"\n　資金 {state.money:,} / {money:,}　建材 {state.materials:,} / {materials:,}"
            rows.append(line)
        text = "\n".join(rows) + (f"\n\n{self.note}" if self.note else "")
        embed = discord.Embed(title="🏙️ 城市建設", description=text, color=PLAYING)
        embed.set_footer(text="捐款出資金，上工出建材（每小時一次），兩者集滿就升級")
        return embed

    def build(self):
        self.clear_items()
        select = discord.ui.Select(
            placeholder="選擇建築", row=0,
            options=[
                discord.SelectOption(label=name, value=name, emoji=b.emoji, default=name == self.target)
                for name, b in town.BUILDINGS.items()
            ],
        )

        async def choose(interaction: discord.Interaction):
            self.target, self.note = select.values[0], ""
            await self.show(interaction)

        select.callback = choose
        self.add_item(select)
        self.button("捐款", Style.success, "💰", self.donate, 1)
        self.button("上工", Style.primary, "⛏️", self.work, 1)
        self.button("貢獻排行", Style.secondary, "🏅", self.ranking, 1)

    async def donate(self, interaction: discord.Interaction):
        await interaction.response.send_modal(DonateModal(self))

    async def work(self, interaction: discord.Interaction):
        def action():
            made, leveled = self.town.work(self.guild, interaction.user.id, self.target, int(time.time()))
            text = f"⛏️ {interaction.user.mention} 為{self.target}生產 {made} 份建材，領到 {town.WORK_WAGE} 元工資"
            return text + self.celebrate(self.target, leveled)

        await self.perform(interaction, action)

    async def ranking(self, interaction: discord.Interaction):
        rows = self.town.contributors(self.guild)
        text = "\n".join(f"{i}. <@{u}>　捐款 {m:,} 元，建材 {w:,} 份" for i, (u, m, w) in enumerate(rows, 1))
        embed = discord.Embed(title="🏅 城市貢獻排行", description=text or "還沒有人貢獻。", color=PLAYING)
        await interaction.response.send_message(embed=embed, ephemeral=True)


@app_commands.guild_only()
class TownCog(commands.Cog):
    def __init__(self, bot):
        self.wallet = bot.wallet
        self.town = town.Town(bot.wallet)

    @app_commands.command(name="農場", description="種植作物，成熟後收成賣錢")
    @app_commands.rename(member="成員")
    @app_commands.describe(member="參觀其他人的農場，不填則打開自己的")
    async def farm(self, interaction: discord.Interaction, member: discord.Member | None = None):
        if member and member.id != interaction.user.id:
            embed = farm_embed(member.display_name, self.town.farm(interaction.guild_id, member.id), "")
            await interaction.response.send_message(embed=embed)
            return
        panel = FarmPanel(self, interaction)
        await interaction.response.send_message(embed=panel.embed(), view=panel)

    @app_commands.command(name="城市", description="和全伺服器一起建設城市，升級後所有人都有加成")
    async def city(self, interaction: discord.Interaction):
        panel = CityPanel(self, interaction)
        await interaction.response.send_message(embed=panel.embed(), view=panel)


async def setup(bot):
    await bot.add_cog(TownCog(bot))
