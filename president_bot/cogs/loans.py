import discord
from discord import app_commands
from discord.ext import commands

from ..loans import MAX_LOAN, YEARLY_RATE, Debt, Loans


def summary(debt: Debt) -> str:
    if not debt.owed:
        return "已全部還清 🎉"
    return f"目前欠款 **{debt.owed:,}** 元，每天利息約 {debt.daily:,.1f} 元"


@app_commands.guild_only()
class LoanCog(commands.GroupCog, group_name="貸款", group_description=f"借錢與還款，年利率 {YEARLY_RATE}"):
    def __init__(self, bot):
        self.loans = Loans(bot.wallet)

    @app_commands.command(name="借款", description=f"年利率 {YEARLY_RATE}（每天 0.3%），每人最多 {MAX_LOAN:,} 元")
    @app_commands.rename(amount="金額")
    async def borrow(self, interaction: discord.Interaction, amount: app_commands.Range[int, 1, MAX_LOAN]):
        debt = self.loans.borrow(interaction.guild_id, interaction.user.id, amount)
        await interaction.response.send_message(f"🏦 {interaction.user.mention} 借了 **{amount:,}** 元\n{summary(debt)}\n還清前不能轉帳給別人")

    @app_commands.command(name="還款", description="先還利息再還本金")
    @app_commands.rename(amount="金額")
    @app_commands.describe(amount="不填則全部還清")
    async def repay(self, interaction: discord.Interaction, amount: app_commands.Range[int, 1, 1_000_000_000] | None = None):
        paid, debt = self.loans.repay(interaction.guild_id, interaction.user.id, amount)
        await interaction.response.send_message(f"🏦 {interaction.user.mention} 還了 **{paid:,}** 元\n{summary(debt)}")

    @app_commands.command(name="查詢", description="查看自己的欠款與利息")
    async def status(self, interaction: discord.Interaction):
        debt = self.loans.debt(interaction.guild_id, interaction.user.id)
        room = MAX_LOAN - -(-debt.principal // 1000)
        text = summary(debt) if debt.owed else "你目前沒有貸款"
        await interaction.response.send_message(f"🏦 {text}\n還能借 **{room:,}** 元，年利率 {YEARLY_RATE}", ephemeral=True)


async def setup(bot):
    await bot.add_cog(LoanCog(bot))
