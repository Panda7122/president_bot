"""同頻道多人一起玩的賭場遊戲：火箭飛天、賽馬。

每局由 run() 這一個流程負責更新公開訊息，按鈕只改變狀態並私下回覆玩家，
避免多人同時操作時，舊畫面蓋掉新畫面。
"""

import asyncio
import logging
import time
from dataclasses import dataclass

import discord
from discord import app_commands
from discord.ext import commands

from ..games import animation, race
from ..games import casino as rules
from ..wallet import InsufficientFunds
from .casino import LOSE, MAX_BET, PLAYING, WIN, Bet, pause

log = logging.getLogger(__name__)
MAX_LINES = 25


@dataclass
class Ticket:
    user_id: int
    amount: int
    bet_id: int
    pick: object = 0
    multiplier: int | None = None  # None 代表尚未結算

    @property
    def net(self) -> int:
        return rules.payout(self.amount, self.multiplier or 0) - self.amount


def listing(lines: list[str]) -> str:
    extra = len(lines) - MAX_LINES
    return "\n".join(lines[:MAX_LINES] + ([f"…還有 {extra} 筆"] if extra > 0 else []))


async def whisper(interaction: discord.Interaction, text: str) -> None:
    await interaction.response.send_message(text, ephemeral=True)


class BetModal(discord.ui.Modal):
    amount = discord.ui.TextInput(label="賭注", placeholder="輸入整數金額", max_length=9)

    def __init__(self, game: "Round", pick: object, title: str):
        super().__init__(title=title)
        self.game = game
        self.pick = pick

    async def on_submit(self, interaction: discord.Interaction):
        text = self.amount.value.replace(",", "").strip()
        bet = int(text) if text.isdecimal() else 0
        if not 1 <= bet <= MAX_BET:
            await whisper(interaction, f"賭注必須是 1 到 {MAX_BET:,} 的整數。")
            return
        await whisper(interaction, self.game.join(interaction.user.id, bet, self.pick))


class Round(discord.ui.View):
    title = ""
    LOBBY_SECONDS = 20.0

    def __init__(self, wallet, interaction: discord.Interaction):
        super().__init__(timeout=None)
        self.wallet = wallet
        self.origin = interaction
        self.guild_id, self.channel_id = interaction.guild_id, interaction.channel_id
        self.host_id = interaction.user.id
        self.tickets: list[Ticket] = []
        self.open = True
        self.start_now = False
        self.changed = asyncio.Event()
        self.closes_at = int(time.time() + self.LOBBY_SECONDS)

    def join(self, user_id: int, bet: int, pick: object = 0) -> str:
        """下注並回傳給玩家的訊息。沒有 await，不會和開局同時發生。"""
        if not self.open:
            return "來不及了，這局已經停止下注。"
        try:
            bet_id = self.wallet.place_bet(self.guild_id, user_id, bet, self.title, self.channel_id)
        except InsufficientFunds as error:
            return str(error)
        self.tickets.append(Ticket(user_id, bet, bet_id, pick))
        self.changed.set()
        return f"下注成功：**{bet:,}** 元"

    def settle(self, ticket: Ticket, multiplier: int) -> None:
        ticket.multiplier = multiplier
        self.wallet.settle(ticket.bet_id, rules.payout(ticket.amount, multiplier))

    def embed(self) -> discord.Embed:
        raise NotImplementedError

    async def play(self) -> None:
        raise NotImplementedError

    async def redraw(self, file: discord.File | None = None) -> None:
        """更新公開訊息。file 會取代訊息中的圖片，不填則保留原本的。"""
        files = {"attachments": [file]} if file else {}
        try:
            await self.origin.edit_original_response(embed=self.embed(), view=self, **files)
        except discord.HTTPException:
            log.warning("無法更新%s訊息", self.title)

    async def cancel(self, reason: str) -> None:
        """取消這局，已下的賭注由 run() 退還。"""
        embed = discord.Embed(title=self.title, description=reason, color=LOSE)
        try:
            await self.origin.edit_original_response(embed=embed, view=None)
        except discord.HTTPException:
            log.warning("無法更新%s訊息", self.title)

    async def wait_change(self, seconds: float) -> None:
        try:
            await asyncio.wait_for(self.changed.wait(), max(0.0, seconds))
        except TimeoutError:
            pass
        self.changed.clear()

    async def press_start(self, interaction: discord.Interaction):
        if interaction.user.id != self.host_id:
            await whisper(interaction, "只有開局的人可以提前開始。")
            return
        self.start_now = True
        self.changed.set()
        await interaction.response.defer()

    async def run(self) -> None:
        try:
            deadline = time.monotonic() + self.LOBBY_SECONDS
            await self.origin.response.send_message(embed=self.embed(), view=self)
            while not self.start_now and time.monotonic() < deadline:
                await self.wait_change(deadline - time.monotonic())
                if not self.start_now and time.monotonic() < deadline:
                    await self.redraw()
            self.open = False
            self.clear_items()
            await self.play()
        finally:
            # 正常結束時都已結算，這裡只處理中途出錯的退款
            self.open = False
            self.stop()
            for ticket in self.tickets:
                if ticket.multiplier is None:
                    self.settle(ticket, 100)


class RocketRound(Round):
    title = "🚀 火箭飛天"
    UPDATE_SECONDS = 1.5

    def __init__(self, wallet, interaction):
        super().__init__(wallet, interaction)
        self.crash = rules.rocket_crash_point()
        self.launched: float | None = None
        self.ended = False
        join = discord.ui.Button(label="加入", style=discord.ButtonStyle.primary, emoji="🎫")
        join.callback = self.press_join
        start = discord.ui.Button(label="立即發射", emoji="🚀")
        start.callback = self.press_start
        self.add_item(join)
        self.add_item(start)

    def ticket_of(self, user_id: int) -> Ticket | None:
        return next((t for t in self.tickets if t.user_id == user_id), None)

    def join(self, user_id, bet, pick=0):
        if self.ticket_of(user_id):
            return "你已經在這架火箭上了。"
        return super().join(user_id, bet, pick)

    async def press_join(self, interaction: discord.Interaction):
        if self.ticket_of(interaction.user.id):
            await whisper(interaction, "你已經在這架火箭上了。")
        else:
            await interaction.response.send_modal(BetModal(self, 0, "加入火箭飛天"))

    def current(self) -> int:
        return rules.rocket_multiplier(time.monotonic() - self.launched) if self.launched else 100

    async def press_jump(self, interaction: discord.Interaction):
        m = self.current()
        ticket = self.ticket_of(interaction.user.id)
        if ticket is None:
            await whisper(interaction, "你沒有參加這局，等下一架吧。")
        elif ticket.multiplier is not None:
            await whisper(interaction, "你已經結算了。")
        elif m >= self.crash:
            await whisper(interaction, "來不及了，火箭已經爆炸！")
        else:
            self.settle(ticket, m)
            self.changed.set()
            await whisper(interaction, f"🪂 在 **{rules.fmt(m)}** 成功跳傘，贏得 **{ticket.net:,}** 元")

    def embed(self):
        def line(t: Ticket) -> str:
            if t.multiplier is None:
                state = "🧑‍🚀 在火箭上" if self.launched else "✅ 已加入"
            elif t.multiplier:
                state = f"🪂 {rules.fmt(t.multiplier)}，贏得 {t.net:,} 元"
            else:
                state = f"💥 損失 {t.amount:,} 元"
            return f"<@{t.user_id}>（{t.amount:,} 元）{state}"

        if self.launched is None:
            head, color = f"火箭將於 <t:{self.closes_at}:R> 發射，按「加入」一起搭乘！", PLAYING
        elif self.ended:
            head = f"{animation.rocket(self.crash, exploded=True)}\n# {rules.fmt(self.crash)} 爆炸"
            color = WIN if any(t.multiplier for t in self.tickets) else LOSE
        else:
            m = min(self.current(), self.crash)
            head, color = f"{animation.rocket(m)}\n# {rules.fmt(m)}", PLAYING
        body = listing([line(t) for t in self.tickets])
        return discord.Embed(title=self.title, description=f"{head}\n\n{body}", color=color)

    async def play(self):
        jump = discord.ui.Button(label="跳傘", style=discord.ButtonStyle.danger, emoji="🪂")
        jump.callback = self.press_jump
        self.add_item(jump)
        self.launched = time.monotonic()
        crash_at = self.launched + rules.rocket_flight_time(self.crash)
        while time.monotonic() < crash_at and any(t.multiplier is None for t in self.tickets):
            await self.redraw()
            await self.wait_change(min(self.UPDATE_SECONDS, crash_at - time.monotonic()))
        for ticket in self.tickets:
            if ticket.multiplier is None:
                self.settle(ticket, 0)
        self.ended = True
        jump.disabled = True
        await self.redraw()


class RaceRound(Round):
    title = "🏇 賽馬"
    LOBBY_SECONDS = 30.0

    def __init__(self, wallet, interaction):
        super().__init__(wallet, interaction)
        self.race = race.new_race()
        self.positions: list[int] | None = None
        self.winner: int | None = None
        for horse, name in enumerate(race.HORSES):
            button = discord.ui.Button(
                label=f"{horse + 1}. {name}", style=discord.ButtonStyle.primary, row=horse // 3
            )
            button.callback = self.make_callback(horse)
            self.add_item(button)
        start = discord.ui.Button(label="立即開賽", emoji="🏁", row=2)
        start.callback = self.press_start
        self.add_item(start)

    def make_callback(self, horse: int):
        async def callback(interaction: discord.Interaction):
            await interaction.response.send_modal(BetModal(self, horse, f"押注 {race.HORSES[horse]}"))

        return callback

    def embed(self):
        def line(t: Ticket) -> str:
            text = f"<@{t.user_id}> 押 {race.HORSES[t.pick]} {t.amount:,} 元"
            if self.winner is None:
                return text
            return f"{text}：" + (f"🎉 贏得 {t.net:,} 元" if t.multiplier else "損失")

        color = PLAYING
        if self.positions is None:
            odds = "\n".join(
                f"{i + 1}. {name}　**{rules.fmt(self.race.multiplier(i))}**" for i, name in enumerate(race.HORSES)
            )
            head = f"<t:{self.closes_at}:R> 停止下注，點馬名即可押注\n\n{odds}"
        else:
            head = race.draw(self.positions)
            if self.winner is not None:
                head += f"\n\n🏆 冠軍：**{race.HORSES[self.winner]}**（{rules.fmt(self.race.multiplier(self.winner))}）"
                color = WIN if any(t.multiplier for t in self.tickets) else LOSE
        body = listing([line(t) for t in self.tickets]) or "還沒有人下注"
        return discord.Embed(title=self.title, description=f"{head}\n\n{body}", color=color)

    async def play(self):
        if not self.tickets:
            await self.cancel("沒有人下注，比賽取消。")
            return
        # 停止下注後才決定冠軍，並在播動畫前結算
        winner = self.race.run()
        for ticket in self.tickets:
            self.settle(ticket, self.race.multiplier(winner) if ticket.pick == winner else 0)
        for self.positions in race.race_positions(winner):
            await self.redraw()
            await pause(0.9)
        self.winner = winner
        await self.redraw()


async def host_round(rounds: dict[int, Round], game: Round) -> None:
    """登記並進行一局，每個頻道同時只有一局。"""
    channel = game.origin.channel_id
    rounds[channel] = game
    try:
        await game.run()
    finally:
        del rounds[channel]


@app_commands.guild_only()
class Party(commands.Cog):
    def __init__(self, bot):
        self.wallet = bot.wallet
        self.rockets: dict[int, RocketRound] = {}
        self.races: dict[int, RaceRound] = {}

    @app_commands.command(name="火箭飛天", description="和同頻道的人一起搭火箭，在爆炸前跳傘")
    @app_commands.rename(bet="賭注")
    async def rocket(self, interaction: discord.Interaction, bet: Bet):
        current = self.rockets.get(interaction.channel_id)
        if current:
            await whisper(interaction, current.join(interaction.user.id, bet))
            return
        game = RocketRound(self.wallet, interaction)
        message = game.join(interaction.user.id, bet)
        if not game.tickets:
            await whisper(interaction, message)
            return
        await host_round(self.rockets, game)

    @app_commands.command(name="賽馬", description="開一場賽馬，同頻道的人都能下注")
    async def horse_race(self, interaction: discord.Interaction):
        if interaction.channel_id in self.races:
            await whisper(interaction, "這個頻道已經有一場賽馬，請直接在那則訊息下注。")
            return
        await host_round(self.races, RaceRound(self.wallet, interaction))


async def setup(bot):
    await bot.add_cog(Party(bot))
