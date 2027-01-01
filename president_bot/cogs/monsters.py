import asyncio
import logging
import time

import discord
from discord import app_commands
from discord.ext import commands, tasks

from ..catalog import catalog
from ..games.casino import rng
from ..monsters import BattleError, Fight, Monsters
from ..stores import Settings
from ..wallet import UserError
from .boards import admin_only, whisper
from .casino import LOSE, WIN

log = logging.getLogger(__name__)
SETTING = "monster_channel"
INTERVAL = (30 * 60, 90 * 60)  # 兩隻怪物之間的秒數
CHAT_SECONDS = 600  # 最近這段時間有人聊天才會出現


class Battle(discord.ui.View):
    """按鈕只改變狀態，由 run() 統一更新訊息，很多人同時攻擊也不會太頻繁。"""

    REFRESH_SECONDS = 1.5

    def __init__(self, rules: Monsters, guild: int, fight: Fight):
        super().__init__(timeout=None)
        self.rules, self.guild, self.fight = rules, guild, fight
        self.changed = asyncio.Event()
        self.message: discord.Message | None = None

    def embed(self) -> discord.Embed:
        m, hp = self.fight.monster, self.fight.hp
        filled = -(-hp * 12 // m.hp)
        text = (
            f"{'🟥' * filled}{'⬛' * (12 - filled)}\n血量 **{hp:,} / {m.hp:,}**　獎金 **{m.reward:,}** 元\n"
            f"<t:{self.fight.until}:R> 逃走｜{len(self.fight.damage)} 人參加\n\n" + "\n".join(self.fight.log)
        )
        embed = discord.Embed(title=f"{m.emoji} {m.name}出現了！", description=text, color=0xE67E22)
        return self.picture(embed)

    def picture(self, embed: discord.Embed) -> discord.Embed:
        image = self.fight.monster.image
        return embed.set_image(url=f"attachment://monster{image.suffix.lower()}") if image else embed

    def files(self) -> list[discord.File]:
        image = self.fight.monster.image
        return [discord.File(image, f"monster{image.suffix.lower()}")] if image else []

    def ending(self) -> discord.Embed:
        m, ranking = self.fight.monster, sorted(self.fight.damage.items(), key=lambda x: -x[1])
        if not self.fight.over:
            return self.picture(discord.Embed(title=f"💨 {m.emoji} {m.name}逃走了", description="這次沒有人拿到獎勵。", color=LOSE))
        shares = self.rules.reward(self.guild, self.fight)
        lines = [f"{i}. <@{user}>　{n:,} 傷害　+**{shares[user]:,}** 元" for i, (user, n) in enumerate(ranking[:20], 1)]
        if len(ranking) > 20:
            lines.append(f"…還有 {len(ranking) - 20} 人也分到獎金")
        return self.picture(discord.Embed(title=f"🎉 擊倒了{m.emoji} {m.name}！", description="\n".join(lines), color=WIN))

    @discord.ui.button(label="攻擊", emoji="⚔️", style=discord.ButtonStyle.danger)
    async def attack(self, interaction: discord.Interaction, _):
        try:
            self.rules.attack(self.guild, interaction.user.id, self.fight, time.time())
        except UserError as error:
            await whisper(interaction, str(error))
            return
        self.changed.set()
        await interaction.response.defer()

    async def edit(self, **changes) -> None:
        try:
            await self.message.edit(**changes)
        except discord.HTTPException:
            log.warning("無法更新怪物訊息")

    async def run(self) -> None:
        try:
            while not self.fight.over and (left := self.fight.until - time.time()) > 0:
                try:
                    await asyncio.wait_for(self.changed.wait(), left)
                except TimeoutError:
                    break
                self.changed.clear()
                if not self.fight.over:
                    await self.edit(embed=self.embed())
                    await asyncio.sleep(self.REFRESH_SECONDS)
        finally:
            self.stop()
        await self.edit(embed=self.ending(), view=None)


@app_commands.guild_only()
@app_commands.default_permissions(manage_guild=True)
class MonsterCog(commands.GroupCog, group_name="怪物", group_description="管理隨機出現的怪物"):
    def __init__(self, bot):
        self.bot = bot
        self.rules = Monsters(bot.wallet, catalog())
        self.settings = Settings(bot.wallet)
        self.battles: dict[int, asyncio.Task | None] = {}  # None 代表正在發送訊息
        self.next: dict[int, float] = {}
        self.chatted: dict[int, float] = {}

    async def cog_load(self):
        self.tick.start()

    async def cog_unload(self):
        self.tick.cancel()
        for task in self.battles.values():
            if task:
                task.cancel()

    @commands.Cog.listener()
    async def on_message(self, message: discord.Message):
        if message.guild and not message.author.bot:
            self.chatted[message.channel.id] = time.time()

    @tasks.loop(seconds=30)
    async def tick(self):
        try:
            await self.step(time.time())
        except Exception:
            log.exception("怪物出現時發生錯誤")

    @tick.before_loop
    async def wait_ready(self):
        await self.bot.wait_until_ready()

    async def step(self, now: float) -> None:
        for guild in self.bot.guilds:
            channel = self.bot.get_channel(int(self.settings.get(guild.id, SETTING) or 0))
            if channel is None or guild.id in self.battles:
                continue
            due = self.next.setdefault(guild.id, now + rng.uniform(*INTERVAL))
            if now >= due and now - self.chatted.get(channel.id, 0) <= CHAT_SECONDS:
                try:
                    await self.spawn(guild.id, channel)
                except BattleError as error:
                    log.warning("怪物無法出現：%s", error)
                    self.next[guild.id] = now + rng.uniform(*INTERVAL)

    async def spawn(self, guild: int, channel) -> None:
        """在頻道放出一隻怪物，失敗時丟出 BattleError。"""
        if guild in self.battles:
            raise BattleError("已經有一隻怪物了，先打倒牠吧。")
        self.battles[guild] = None
        battle = Battle(self.rules, guild, self.rules.start(int(time.time())))
        try:
            battle.message = await channel.send(embed=battle.embed(), files=battle.files(), view=battle)
        except discord.HTTPException as error:
            del self.battles[guild]
            raise BattleError("機器人無法在這個頻道發送訊息或圖片。") from error
        self.battles[guild] = asyncio.create_task(self.fight(guild, battle))

    async def fight(self, guild: int, battle: Battle) -> None:
        try:
            await battle.run()
        except Exception:
            log.exception("打怪時發生錯誤")
        finally:
            self.battles.pop(guild, None)
            self.next[guild] = time.time() + rng.uniform(*INTERVAL)

    @app_commands.command(name="設定頻道", description="設定怪物出現的頻道，不填則停止出現")
    @app_commands.rename(channel="頻道")
    async def set_channel(self, interaction: discord.Interaction, channel: discord.TextChannel | None = None):
        if not await admin_only(interaction):
            return
        self.settings.set(interaction.guild_id, SETTING, str(channel.id) if channel else "")
        self.next.pop(interaction.guild_id, None)
        text = f"👾 怪物會不定時出現在 {channel.mention}，大約每 30 到 90 分鐘一隻" if channel else "怪物不會再自動出現"
        await interaction.response.send_message(text)

    @app_commands.command(name="召喚", description="在這個頻道立刻召喚一隻怪物")
    async def summon(self, interaction: discord.Interaction):
        if not await admin_only(interaction):
            return
        await interaction.response.defer(ephemeral=True)
        await self.spawn(interaction.guild_id, interaction.channel)
        await interaction.followup.send("已召喚怪物", ephemeral=True)


async def setup(bot):
    await bot.add_cog(MonsterCog(bot))
