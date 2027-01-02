import discord
from discord import app_commands
from discord.ext import commands

from ..family import Family
from ..loans import Loans
from ..town import Town
from ..wallet import DAILY_REWARD, FEE_PERCENT


@app_commands.guild_only()
class Economy(commands.Cog):
    def __init__(self, bot):
        self.wallet = bot.wallet
        self.town = Town(bot.wallet)
        self.loans = Loans(bot.wallet)
        self.family = Family(bot.wallet)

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

    @app_commands.command(name="轉帳", description=f"把錢轉給其他成員，另收 {FEE_PERCENT}% 手續費，送出後無法取消")
    @app_commands.rename(member="成員", amount="金額")
    async def transfer(
        self, interaction: discord.Interaction, member: discord.Member, amount: app_commands.Range[int, 1, 1_000_000_000]
    ):
        sender = interaction.user
        if member.bot or member.id == sender.id:
            text = "不能轉帳給機器人。" if member.bot else "不能轉帳給自己。"
            await interaction.response.send_message(text, ephemeral=True)
            return
        if self.loans.debt(interaction.guild_id, sender.id).owed:
            await interaction.response.send_message("還有貸款沒還清，不能轉帳。請先用 `/貸款 還款`。", ephemeral=True)
            return
        fee = self.wallet.transfer(interaction.guild_id, sender.id, member.id, amount)
        money = self.wallet.balance(interaction.guild_id, sender.id)
        await interaction.response.send_message(
            f"💸 {sender.mention} 轉給 {member.mention} **{amount:,}** 元（手續費 {fee:,} 元），自己還有 **{money:,}** 元",
            allowed_mentions=discord.AllowedMentions(users=[member]),  # 只通知收款人
        )

    @app_commands.command(name="簽到", description="領取每日獎勵，台灣時間 00:00 換日")
    async def daily(self, interaction: discord.Interaction):
        bonus = self.town.bonus(interaction.guild_id, "銀行")
        married = self.family.daily_bonus(interaction.guild_id, interaction.user.id, DAILY_REWARD + bonus)
        bonus += married
        if self.wallet.claim_daily(interaction.guild_id, interaction.user.id, bonus=bonus):
            money = self.wallet.balance(interaction.guild_id, interaction.user.id)
            await interaction.response.send_message(
                f"📅 簽到成功，獲得 **{DAILY_REWARD + bonus:,}** 元{f'（含已婚加成 {married:,}）' if married else ''}，目前有 **{money:,}** 元"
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
