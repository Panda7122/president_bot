import time

import discord
from discord import app_commands
from discord.ext import commands

from ..games import heist
from ..town import Town
from .casino import LOSE, PLAYING, WIN, pause
from .party import Round, host_round, whisper

Style = discord.ButtonStyle
COOLDOWN = 2 * 3_600
KEY = "搶劫"


class HeistRound(Round):
    """裝備費以 Round 的賭注機制預扣，取消或中途出錯會自動退還。"""

    title = "🦹 搶劫行動"
    LOBBY_SECONDS = 60.0
    VOTE_SECONDS = 25.0
    MAX_CREW = 6

    def __init__(self, wallet, town: Town, interaction, target: heist.Target):
        super().__init__(wallet, interaction)
        self.town, self.target = town, target
        self.heist: heist.Heist | None = None
        self.votes: dict[int, int] = {}
        self.voting = False
        self.log: list[str] = []
        self.ends = 0
        for role, emoji in heist.ROLES.items():
            button = discord.ui.Button(label=role, style=Style.primary, emoji=emoji)
            button.callback = self.make_join(role)
            self.add_item(button)
        start = discord.ui.Button(label="出發", style=Style.success, emoji="🚐", row=1)
        start.callback = self.press_start
        self.add_item(start)

    def enlist(self, user: int, role: str) -> str:
        """加入或更換角色，回傳給玩家的訊息。"""
        if not self.open:
            return "來不及了，他們已經出發。"
        for ticket in self.tickets:
            if ticket.user_id == user:
                ticket.pick = role
                self.changed.set()
                return f"已改為{role}。"
        until = self.town.ready_at(self.guild_id, user, KEY)
        if until > time.time():
            return f"風頭還沒過，<t:{until}:R> 才能再行動。"
        if len(self.tickets) >= self.MAX_CREW:
            return "隊伍已滿。"
        before = len(self.tickets)
        message = self.join(user, self.target.gear, role)
        return f"你以{role}的身分加入，裝備費 {self.target.gear:,} 元" if len(self.tickets) > before else message

    def make_join(self, role: str):
        async def callback(interaction: discord.Interaction):
            await whisper(interaction, self.enlist(interaction.user.id, role))

        return callback

    def make_vote(self, choice: int):
        async def callback(interaction: discord.Interaction):
            if all(t.user_id != interaction.user.id for t in self.tickets):
                await whisper(interaction, "你不是這次行動的隊員。")
            elif not self.voting:
                await whisper(interaction, "投票已經結束。")
            else:
                self.votes[interaction.user.id] = choice
                self.changed.set()
                await interaction.response.defer()

        return callback

    def embed(self):
        t = self.target
        crew = "\n".join(f"{heist.ROLES[x.pick]} <@{x.user_id}>（{x.pick}）" for x in self.tickets)
        head = f"目標：{t.emoji} **{t.name}**"
        if self.heist is None:
            text = (
                f"{head}\n至少 {t.crew} 人｜裝備費每人 {t.gear:,} 元｜基本收穫每人 {t.loot:,} 元\n"
                f"選擇角色加入，隊伍有對應角色時該選項成功率 +{heist.ROLE_BONUS}%\n<t:{self.closes_at}:R> 出發\n\n{crew}"
            )
            return discord.Embed(title=self.title, description=text, color=PLAYING)
        h = self.heist
        state = f"收穫 ×{h.multiplier / 100:.2f}｜警報 {'🚨' * h.alarms or '無'}（{heist.MAX_ALARMS} 次就被捕）"
        text, color = f"{head}\n{state}\n\n" + "\n".join(self.log), PLAYING
        if self.voting:
            options = "\n".join(
                f"{i + 1}. {o.text}（{o.role}）　成功率 **{h.chance(i)}%**，收穫 ×{o.bonus / 100:g}　{'🗳️' * list(self.votes.values()).count(i)}"
                for i, o in enumerate(h.event.options)
            )
            text += f"\n\n**第 {h.stage + 1} 關：{h.event.text}**\n{options}\n<t:{self.ends}:R> 投票截止"
        elif h.done:
            if h.caught:
                text += "\n\n🚔 **全員被捕！**裝備費被沒收"
                color = LOSE
            else:
                text += f"\n\n💰 **行動成功！**每人獲得 **{h.payout - self.target.gear:,}** 元，裝備費退還"
                color = WIN
        return discord.Embed(title=self.title, description=f"{text}\n\n{crew}", color=color)

    async def play(self):
        if len(self.tickets) < self.target.crew:
            await self.cancel(f"{self.target.name}至少需要 {self.target.crew} 人，行動取消，裝備費已退還。")
            return
        roles = {t.user_id: t.pick for t in self.tickets}
        self.heist = h = heist.Heist(self.target, roles, self.town.bonus(self.guild_id, "警察局"))
        until = int(time.time() + COOLDOWN)
        for user in roles:
            self.town.set_cooldown(self.guild_id, user, KEY, until)
        while not h.done:
            self.votes, self.voting = {}, True
            self.clear_items()
            for i, option in enumerate(h.event.options):
                button = discord.ui.Button(label=f"{i + 1}. {option.text}", style=(Style.success, Style.primary, Style.danger)[i])
                button.callback = self.make_vote(i)
                self.add_item(button)
            self.ends = int(time.time() + self.VOTE_SECONDS)
            deadline = time.monotonic() + self.VOTE_SECONDS
            self.changed.clear()
            await self.redraw()
            while len(self.votes) < len(roles) and time.monotonic() < deadline:
                await self.wait_change(deadline - time.monotonic())
                await self.redraw()
            self.voting = False
            self.clear_items()
            event, choice = h.event, h.decide(self.votes)
            success = h.attempt(choice)
            self.log.append(f"{'✅' if success else '🚨'} {event.text}：{event.options[choice].text}，{'成功' if success else '失敗，觸發警報'}")
            if h.done:
                break
            await self.redraw()
            await pause(2.5)
        for ticket in self.tickets:
            ticket.multiplier = 0
            self.wallet.settle(ticket.bet_id, h.payout)
        await self.redraw()


@app_commands.guild_only()
class HeistCog(commands.Cog):
    def __init__(self, bot):
        self.wallet = bot.wallet
        self.town = Town(bot.wallet)
        self.rounds: dict[int, HeistRound] = {}

    @app_commands.command(name="搶劫", description="組隊搶劫 NPC 目標，分工合作闖過三關")
    @app_commands.rename(name="目標", role="角色")
    @app_commands.choices(
        name=[
            app_commands.Choice(name=f"{t.name}（至少 {t.crew} 人，裝備費 {t.gear}）", value=t.name) for t in heist.TARGETS.values()
        ],
        role=[app_commands.Choice(name=role, value=role) for role in heist.ROLES],
    )
    async def rob(self, interaction: discord.Interaction, name: str, role: str):
        if interaction.channel_id in self.rounds:
            await whisper(interaction, "這個頻道已經有一場行動，請在那則訊息選擇角色加入。")
            return
        game = HeistRound(self.wallet, self.town, interaction, heist.TARGETS[name])
        message = game.enlist(interaction.user.id, role)
        if not game.tickets:
            await whisper(interaction, message)
            return
        await host_round(self.rounds, game)


async def setup(bot):
    await bot.add_cog(HeistCog(bot))
