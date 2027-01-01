import time

import discord
from discord import app_commands
from discord.ext import commands

from ..abilities import Abilities
from ..catalog import Good, catalog
from ..games import heist
from ..shop import HEIST, Items
from ..town import Town
from .casino import LOSE, PLAYING, WIN, pause
from .party import Round, host_round, whisper
from .shop import label

Style = discord.ButtonStyle
COOLDOWN = 2 * 3_600
KEY = "搶劫"
WIN_EXP, LOSE_EXP = 15, 8


class HeistRound(Round):
    """裝備費以 Round 的賭注機制預扣，取消或中途出錯會自動退還。"""

    title = "🦹 搶劫行動"
    LOBBY_SECONDS = 60.0
    VOTE_SECONDS = 25.0
    MAX_CREW = 6

    def __init__(self, items: Items, town: Town, interaction, target: heist.Target):
        super().__init__(items.wallet, interaction)
        self.items, self.town, self.target = items, town, target
        self.abilities = Abilities(items.wallet)
        self.trained: list[str] = []
        self.bringing: set[int] = set()  # 要帶道具的隊員
        self.used: list[tuple[int, Good]] = []
        self.heist: heist.Heist | None = None
        self.votes: dict[int, int] = {}
        self.voting = False
        self.log: list[str] = []
        self.ends = 0
        for role, (emoji, _) in heist.ROLES.items():
            button = discord.ui.Button(label=role, style=Style.primary, emoji=emoji)
            button.callback = self.make_join(role)
            self.add_item(button)
        start = discord.ui.Button(label="出發", style=Style.success, emoji="🚐", row=1)
        start.callback = self.press_start
        self.add_item(start)
        bring = discord.ui.Button(label="帶道具", style=Style.secondary, emoji="🧰", row=1)
        bring.callback = self.press_bring
        self.add_item(bring)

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

    def bring(self, user: int) -> str:
        """切換要不要帶道具，回傳給玩家的訊息。"""
        if not self.open:
            return "來不及了，他們已經出發。"
        if all(t.user_id != user for t in self.tickets):
            return "請先選擇角色加入。"
        if user in self.bringing:
            self.bringing.remove(user)
            self.changed.set()
            return "這次不帶道具。"
        goods = [g for kind in HEIST if (g := self.items.best(self.guild_id, user, kind))]
        if not goods:
            return "你沒有搶劫用的道具，可以到 `/商店` 購買。"
        self.bringing.add(user)
        self.changed.set()
        return f"會帶 {'、'.join(label(g) for g in goods)}，出發時各消耗一次。再按一次可以取消。\n影響全隊的道具每種只會用掉一個，隊友已經帶了更好的就不會用到你的。"

    async def press_bring(self, interaction: discord.Interaction):
        await whisper(interaction, self.bring(interaction.user.id))

    def use_items(self) -> None:
        """出發時消耗道具：背包各用各的，其他每種只用全隊最好的一個。"""
        owners = [t.user_id for t in self.tickets if t.user_id in self.bringing]
        with self.items.db:
            for kind in HEIST:
                found = [(user, good) for user in owners if (good := self.items.best(self.guild_id, user, kind))]
                if kind != "heist_loot" and found:
                    found = [max(found, key=lambda x: x[1].power)]
                for user, good in found:
                    self.items._spend(self.guild_id, user, good)
                self.used += found

    def return_items(self) -> None:
        for user, good in self.used:
            self.items.give_back(self.guild_id, user, good)
        self.used = []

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

    def skill(self, user: int, role: str) -> str:
        name = heist.ROLES[role][1]
        licensed = role == heist.DRIVER and self.abilities.licensed(self.guild_id, user)
        return f"{name} {self.abilities.level(self.guild_id, user, name)} 級" + ("・🪪 有駕照" if licensed else "")

    def option_line(self, i: int, option: heist.Option) -> str:
        h, user = self.heist, self.heist.performer(i)
        who = f"<@{user}>" if user else f"沒有{option.role}"
        votes = "🗳️" * list(self.votes.values()).count(i)
        return f"{i + 1}. {option.text}\n　{heist.ROLES[option.role][0]} {who}　成功率 **{h.chance(i)}%**　收穫 ×{heist.ODDS[i][1] / 100:g}　{votes}"

    def embed(self):
        t = self.target
        crew = "\n".join(f"{heist.ROLES[x.pick][0]} <@{x.user_id}>（{x.pick}・{self.skill(x.user_id, x.pick)}）{' 🧰' if self.heist is None and x.user_id in self.bringing else ''}" for x in self.tickets)
        head = f"目標：{t.emoji} **{t.name}**"
        if self.heist is None:
            text = (
                f"{head}\n至少 {t.crew} 人｜裝備費每人 {t.gear:,} 元｜基本收穫每人 {t.loot:,} 元\n"
                f"{' → '.join(p.emoji + p.name for p in heist.PHASES)}\n"
                f"隊伍有對應角色時成功率 +{heist.ROLE_BONUS}%，能力每級再 +1%；車手有駕照時逃脫再 +{heist.LICENSE_BONUS}%\n<t:{self.closes_at}:R> 出發\n\n{crew}"
            )
            return discord.Embed(title=self.title, description=text, color=PLAYING)
        h = self.heist
        state = f"收穫 ×{h.multiplier / 100:.2f}｜警報 {'🚨' * h.alarms or '無'}（{heist.MAX_ALARMS} 次就被捕）"
        if self.used:
            state += "\n道具：" + "、".join(f"{label(good)}（<@{user}>）" for user, good in self.used)
        text, color = f"{head}\n{state}\n\n" + "\n".join(self.log), PLAYING
        if self.voting:
            options = "\n".join(self.option_line(i, o) for i, o in enumerate(h.event.options))
            text += f"\n\n**第 {h.stage + 1} 關 {h.phase.emoji} {h.phase.name}：{h.event.text}**\n{options}\n<t:{self.ends}:R> 投票截止"
        elif h.done:
            if h.caught:
                text += "\n\n🚔 **全員被捕！**裝備費被沒收"
                color = LOSE
            else:
                text += f"\n\n💰 **行動成功！**" + ("但逃跑時掉了一半的收穫。" if h.dropped else "") + f"每人獲得 **{h.loot:,}** 元，裝備費退還"
                text += "".join(f"\n{label(good)}：<@{user}> 多拿 **{h.extra(user):,}** 元" for user, good in self.used if good.type == "heist_loot")
                color = WIN
            if self.trained:
                text += "\n\n" + "\n".join(self.trained)
        return discord.Embed(title=self.title, description=f"{text}\n\n{crew}", color=color)

    async def play(self):
        if len(self.tickets) < self.target.crew:
            await self.cancel(f"{self.target.name}至少需要 {self.target.crew} 人，行動取消，裝備費已退還。")
            return
        roles = {t.user_id: t.pick for t in self.tickets}
        self.use_items()
        power = {good.type: good.power for _, good in self.used}
        self.heist = h = heist.Heist(
            self.target, roles, self.town.bonus(self.guild_id, "警察局"), tool=power.get("heist_chance", 0),
            shields=int("heist_alarm" in power), bags={user: good.power for user, good in self.used if good.type == "heist_loot"},
            levels={user: self.abilities.level(self.guild_id, user, heist.ROLES[role][1]) for user, role in roles.items()},
            licensed={user for user in roles if self.abilities.licensed(self.guild_id, user)},
        )
        until = int(time.time() + COOLDOWN)
        for user in roles:
            self.town.set_cooldown(self.guild_id, user, KEY, until)
        try:
            await self.run_stages(h)
        except BaseException:
            self.return_items()  # 裝備費由 Round 退還
            raise
        for ticket in self.tickets:
            ticket.multiplier = 0
            self.wallet.settle(ticket.bet_id, h.payout(ticket.user_id))
            note = self.abilities.train(self.guild_id, ticket.user_id, heist.ROLES[ticket.pick][1], LOSE_EXP if h.caught else WIN_EXP)
            if note:
                self.trained.append(f"<@{ticket.user_id}> {note}")
        await self.redraw()

    async def run_stages(self, h: heist.Heist) -> None:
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
            while len(self.votes) < len(h.roles) and time.monotonic() < deadline:
                await self.wait_change(deadline - time.monotonic())
                await self.redraw()
            self.voting = False
            self.clear_items()
            phase, choice = h.phase, h.decide(self.votes)
            option, user, shields = h.event.options[choice], h.performer(choice), h.shields
            success = h.attempt(choice)
            result = option.win if success else option.lose + ("，但煙霧擋下了警報" if h.shields < shields else "，觸發警報")
            who = f"<@{user}> " if user else ""
            self.log.append(f"{'✅' if success else '💨' if h.shields < shields else '🚨'} {phase.emoji} {who}{option.text}：{result}")
            if h.done:
                break
            await self.redraw()
            await pause(2.5)


@app_commands.guild_only()
class HeistCog(commands.Cog):
    def __init__(self, bot):
        self.items = Items(bot.wallet, catalog())
        self.town = Town(bot.wallet)
        self.rounds: dict[int, HeistRound] = {}

    @app_commands.command(name="搶劫", description="組隊搶劫 NPC 目標，闖過潛行、駭客、強攻與逃脫四關")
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
        game = HeistRound(self.items, self.town, interaction, heist.TARGETS[name])
        message = game.enlist(interaction.user.id, role)
        if not game.tickets:
            await whisper(interaction, message)
            return
        await host_round(self.rounds, game)


async def setup(bot):
    await bot.add_cog(HeistCog(bot))
