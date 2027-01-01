import discord
from discord import app_commands
from discord.ext import commands

from ..town import Town
from ..wallet import DAILY_REWARD


@app_commands.guild_only()
class Economy(commands.Cog):
    def __init__(self, bot):
        self.wallet = bot.wallet
        self.town = Town(bot.wallet)

    @app_commands.command(name="錢包", description="查看自己或其他成員的餘額")
    @app_commands.rename(member="成員")
    @app_commands.describe(member="不填則查看自己")
    async def balance(self, interaction: discord.Interaction, member: discord.Member | None = None):
        target = member or interaction.user
        if target.bot:
            await interaction.response.send_message("機器人沒有錢包。", ephemeral=True)
            return
        money = self.wallet.balance(interaction.guild_id, target.id)
        await interaction.response.send_message(f"💰 {target.mention} 有 **{money:,}** 元")

    @app_commands.command(name="簽到", description="領取每日獎勵，台灣時間 00:00 換日")
    async def daily(self, interaction: discord.Interaction):
        bonus = self.town.bonus(interaction.guild_id, "銀行")
        if self.wallet.claim_daily(interaction.guild_id, interaction.user.id, bonus=bonus):
            money = self.wallet.balance(interaction.guild_id, interaction.user.id)
            await interaction.response.send_message(
                f"📅 簽到成功，獲得 **{DAILY_REWARD + bonus:,}** 元，目前有 **{money:,}** 元"
            )
        else:
            await interaction.response.send_message("今天已經簽到過了，明天再來。", ephemeral=True)

    @app_commands.command(name="排行榜", description="查看最有錢的 10 位成員")
    async def leaderboard(self, interaction: discord.Interaction):
        rows = self.wallet.top(interaction.guild_id)
        text = "\n".join(f"{i}. <@{user}>：{money:,} 元" for i, (user, money) in enumerate(rows, 1))
        await interaction.response.send_message(
            embed=discord.Embed(title="🏆 富豪排行榜", description=text or "還沒有人有錢包。", color=0xF1C40F)
        )


async def setup(bot):
    await bot.add_cog(Economy(bot))
