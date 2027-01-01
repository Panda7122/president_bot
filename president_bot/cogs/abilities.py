"""查看能力值與駕照。"""

import discord
from discord import app_commands
from discord.ext import commands

from ..abilities import ABILITIES, DAILY_EXP, MAX_LEVEL, Abilities, level_exp, level_of
from ..catalog import catalog
from .boards import whisper
from .casino import PLAYING


def progress(exp: int) -> str:
    level = level_of(exp)
    if level >= MAX_LEVEL:
        return "🟩" * 8 + " 滿級"
    start, end = level_exp(level), level_exp(level + 1)
    done = (exp - start) * 8 // (end - start)
    return "🟩" * done + "⬜" * (8 - done) + f" {exp - start}/{end - start}"


@app_commands.guild_only()
class AbilityCog(commands.Cog):
    def __init__(self, bot):
        self.abilities = Abilities(bot.wallet)

    @app_commands.command(name="能力", description="查看自己或其他成員的能力值與駕照")
    @app_commands.rename(member="成員")
    @app_commands.describe(member="不填則查看自己")
    async def show(self, interaction: discord.Interaction, member: discord.Member | None = None):
        target = member or interaction.user
        if target.bot:
            await whisper(interaction, "機器人沒有能力值。")
            return
        lines = []
        for name, exp in self.abilities.exp(interaction.guild_id, target.id).items():
            emoji, effect, training = ABILITIES[name]
            jobs = [j.name for j in catalog().jobs.values() if j.train == name]
            training += f"、工作（{'、'.join(jobs)}）" if jobs else ""
            lines.append(f"{emoji} **{name} {level_of(exp)} 級**　{progress(exp)}\n　影響：{effect}\n　訓練：{training}")
        owned = self.abilities.licensed(interaction.guild_id, target.id)
        text = f"{target.mention}\n\n" + "\n".join(lines) + f"\n\n🪪 駕照：{'有' if owned else '沒有，可以到 `/商店` 報考'}"
        embed = discord.Embed(title="📊 能力值", description=text, color=PLAYING)
        await interaction.response.send_message(embed=embed.set_footer(text=f"每項能力每天最多 {DAILY_EXP} 經驗，最高 {MAX_LEVEL} 級"))


async def setup(bot):
    await bot.add_cog(AbilityCog(bot))
