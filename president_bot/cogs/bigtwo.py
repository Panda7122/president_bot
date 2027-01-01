import asyncio
import logging
import time

import discord
from discord import app_commands
from discord.ext import commands

from ..games import bigtwo, card_image
from .boards import Records, whisper
from .casino import LOSE, PLAYING, WIN, image_file

log = logging.getLogger(__name__)
Style = discord.ButtonStyle
Card = tuple[str, str]


class HandPanel(discord.ui.View):
    """只有自己看得到的手牌與出牌介面，整局都能重複使用。"""

    def __init__(self, table: "BigTwoTable", user: int):
        super().__init__(timeout=None)
        self.table, self.user = table, user
        self.build()

    @property
    def hand(self) -> list[Card]:
        return self.table.game.hands[self.user]

    def build(self) -> None:
        self.clear_items()
        self.chosen: list[Card] = []
        if not self.hand or self.table.over:
            self.stop()
            return
        self.select = discord.ui.Select(
            placeholder="選擇要出的牌（最多 5 張）", max_values=min(5, len(self.hand)),
            options=[discord.SelectOption(label=f"{suit} {rank}", value=f"{rank}{suit}") for rank, suit in self.hand],
        )
        self.select.callback = self.choose
        self.add_item(self.select)
        for label, style, callback in (
            ("出牌", Style.success, self.play), ("Pass", Style.secondary, self.skip), ("重新整理", Style.secondary, self.refresh),
        ):
            button = discord.ui.Button(label=label, style=style)
            button.callback = callback
            self.add_item(button)

    def content(self, note: str = "") -> str:
        game = self.table.game
        if self.table.over:
            return "這局已經結束了。"
        turn = "**輪到你了！**" if game.turn == self.user else f"等待 <@{game.turn}> 出牌"
        return f"{turn}\n{note}".strip()

    def files(self) -> list[discord.File]:
        return [image_file(card_image.draw_rows([("", self.hand)]), "hand.png")] if self.hand else []

    async def choose(self, interaction: discord.Interaction):
        self.chosen = [(value[:-1], value[-1]) for value in self.select.values]
        await interaction.response.defer()

    async def act(self, interaction: discord.Interaction, action) -> None:
        note = ""
        if not self.table.over and self.table.game.turn != self.user:
            note = "⚠️ 還沒輪到你。"
        elif not self.table.over:
            try:
                action()
                self.table.acted()
            except ValueError as error:
                note = f"⚠️ {error}"
        await self.refresh(interaction, note)

    async def refresh(self, interaction: discord.Interaction, note: str = "") -> None:
        self.build()
        await interaction.response.edit_message(content=self.content(note), attachments=self.files(), view=self)

    async def play(self, interaction: discord.Interaction):
        await self.act(interaction, lambda: self.table.game.play(self.chosen))

    async def skip(self, interaction: discord.Interaction):
        await self.act(interaction, self.table.game.skip)


class BigTwoTable(discord.ui.View):
    LOBBY_SECONDS = 120.0
    TURN_SECONDS = 60.0

    def __init__(self, records: Records, interaction: discord.Interaction):
        super().__init__(timeout=None)
        self.records = records
        self.origin = interaction
        self.host = interaction.user.id
        self.players = [self.host]
        self.game: bigtwo.BigTwo | None = None
        self.over = False
        self.note = ""
        self.message: discord.PartialMessage | None = None
        self.changed = asyncio.Event()
        self.started = False
        self.until = time.time() + self.LOBBY_SECONDS
        self.idle = 0  # 連續逾時次數
        self.button("加入", Style.primary, self.press_join)
        self.button("開始", Style.success, self.press_start)

    def button(self, label: str, style: Style, callback) -> None:
        item = discord.ui.Button(label=label, style=style)
        item.callback = callback
        self.add_item(item)

    async def press_join(self, interaction: discord.Interaction):
        if interaction.user.id in self.players:
            await whisper(interaction, "你已經加入了。")
        elif self.started or len(self.players) >= 4:
            await whisper(interaction, "人數已滿或已經開始。")
        else:
            self.players.append(interaction.user.id)
            self.started = len(self.players) == 4
            self.changed.set()
            await interaction.response.defer()

    async def press_start(self, interaction: discord.Interaction):
        if interaction.user.id != self.host:
            await whisper(interaction, "只有開局的人可以開始。")
        elif len(self.players) < 2:
            await whisper(interaction, "至少需要 2 人。")
        else:
            self.started = True
            self.changed.set()
            await interaction.response.defer()

    async def press_hand(self, interaction: discord.Interaction):
        if interaction.user.id not in self.players:
            await whisper(interaction, "你不在這局，可以在旁邊觀戰。")
            return
        if self.over:
            await whisper(interaction, "這局已經結束了。")
            return
        panel = HandPanel(self, interaction.user.id)
        await interaction.response.send_message(panel.content(), files=panel.files(), view=panel, ephemeral=True)

    def acted(self) -> None:
        self.idle, self.note = 0, ""
        self.changed.set()

    def embed(self) -> discord.Embed:
        if self.game is None:
            people = "\n".join(f"<@{p}>" for p in self.players)
            text = f"2 到 4 人，滿 4 人自動開始\n<t:{int(self.until)}:R> 截止\n\n{people}"
            return discord.Embed(title="🃏 大老二", description=text, color=PLAYING)
        g = self.game
        rows = []
        for p in self.players:
            state = "　Pass" if p in g.passed else ""
            rows.append(f"{'▶️' if p == g.turn and not self.over else '▫️'} <@{p}>　剩 **{len(g.hands[p])}** 張{state}")
        if g.winner:
            head = f"🏆 <@{g.winner}> 出完所有手牌，獲勝！"
        elif self.over:
            head = "太久沒有人操作，這局取消，不計入戰績。"
        else:
            head = f"輪到 <@{g.turn}>，<t:{int(self.until)}:R> 逾時自動處理"
            head += "" if g.table else "\n由他重新出牌，任何牌型都可以"
        if g.table:
            head += f"\n\n桌上：<@{g.owner}> 出的**{bigtwo.classify(g.table)[0]}**"
        embed = discord.Embed(
            title="🃏 大老二", description=f"{head}\n{self.note}\n\n" + "\n".join(rows), color=WIN if g.winner else PLAYING
        )
        return embed.set_image(url="attachment://table.png") if g.table else embed

    async def redraw(self) -> None:
        files = []
        if self.game and self.game.table:
            files = [image_file(card_image.draw_rows([("", self.game.table)]), "table.png")]
        try:
            await self.message.edit(embed=self.embed(), attachments=files, view=self)
        except discord.HTTPException:
            log.warning("無法更新大老二訊息")

    async def wait(self, seconds: float) -> bool:
        """等待狀態改變，逾時回傳 False。"""
        try:
            await asyncio.wait_for(self.changed.wait(), max(0.0, seconds))
            return True
        except TimeoutError:
            return False

    async def run(self) -> None:
        await self.origin.response.send_message(embed=self.embed(), view=self)
        # 一局可能超過 15 分鐘，互動權杖會過期，所以改用機器人的身分編輯訊息
        sent = await self.origin.original_response()
        channel = self.origin.client.get_partial_messageable(self.origin.channel_id)
        self.message = channel.get_partial_message(sent.id)
        while not self.started and await self.wait(self.until - time.time()):
            self.changed.clear()
            if not self.started:
                await self.redraw()
        self.clear_items()
        if len(self.players) < 2:
            self.stop()
            embed = discord.Embed(title="🃏 大老二", description="人數不足，已取消。", color=LOSE)
            await self.message.edit(embed=embed, view=None)
            return
        self.started = True
        self.game = game = bigtwo.BigTwo(self.players)
        self.button("看手牌／出牌", Style.primary, self.press_hand)
        while game.winner is None:
            self.changed.clear()
            self.until = time.time() + self.TURN_SECONDS
            await self.redraw()
            if not await self.wait(self.TURN_SECONDS):
                slow = game.turn
                self.idle += 1
                if self.idle > len(self.players) * 2:
                    break
                game.auto()
                self.note = f"⏰ <@{slow}> 逾時，已自動處理"
        self.over = True
        self.clear_items()
        self.stop()
        if game.winner:
            self.records.add(self.origin.guild_id, "大老二", self.players, self.players.index(game.winner))
        await self.redraw()


@app_commands.guild_only()
class BigTwoCog(commands.Cog):
    def __init__(self, bot):
        self.records = Records(bot.wallet)

    @app_commands.command(name="大老二", description="2 到 4 人的大老二，最先出完手牌的人獲勝")
    async def bigtwo(self, interaction: discord.Interaction):
        await BigTwoTable(self.records, interaction).run()


async def setup(bot):
    await bot.add_cog(BigTwoCog(bot))
