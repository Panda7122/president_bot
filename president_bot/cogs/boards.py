"""兩人棋類的邀請、對局與戰績。"""

import asyncio
import logging
import time
from typing import Literal

import discord
from discord import app_commands
from discord.ext import commands

from ..abilities import Abilities
from ..games.boards import Banqi, BoardGame, Go, WesternChess, Xiangqi
from ..games.casino import rng
from .casino import LOSE, PLAYING, WIN, image_file

log = logging.getLogger(__name__)
Style = discord.ButtonStyle
INVITE_SECONDS = 120

SCHEMA = """
CREATE TABLE IF NOT EXISTS game_records (
    guild_id INTEGER NOT NULL, user_id INTEGER NOT NULL, game TEXT NOT NULL,
    wins INTEGER NOT NULL DEFAULT 0, losses INTEGER NOT NULL DEFAULT 0, draws INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (guild_id, user_id, game)
);
"""


class Records:
    def __init__(self, wallet):
        self.db = wallet.db
        self.db.executescript(SCHEMA)
        self.abilities = Abilities(wallet)

    def add(self, guild: int, game: str, players: list[int], winner: int | None) -> None:
        """winner 為 players 的索引，None 代表和棋。"""
        with self.db:
            for i, user in enumerate(players):
                column = "draws" if winner is None else "wins" if i == winner else "losses"
                self.db.execute(
                    f"INSERT INTO game_records (guild_id, user_id, game, {column}) VALUES (?, ?, ?, 1) "
                    f"ON CONFLICT DO UPDATE SET {column} = {column} + 1", (guild, user, game)
                )
                self.abilities._train(guild, user, "技術", 8)

    def of(self, guild: int, user: int) -> list[tuple[str, int, int, int]]:
        return self.db.execute(
            "SELECT game, wins, losses, draws FROM game_records WHERE guild_id = ? AND user_id = ? ORDER BY game", (guild, user)
        ).fetchall()


async def whisper(interaction: discord.Interaction, text: str) -> None:
    await interaction.response.send_message(text, ephemeral=True)


async def admin_only(interaction: discord.Interaction) -> bool:
    if interaction.user.guild_permissions.manage_guild:
        return True
    await whisper(interaction, "需要「管理伺服器」權限。")
    return False


class TextModal(discord.ui.Modal):
    """輸入一行文字。handler 收到 (interaction, 文字)。"""

    def __init__(self, title: str, label: str, placeholder: str, handler, max_length: int = 12):
        super().__init__(title=title)
        self.field = discord.ui.TextInput(label=label, placeholder=placeholder[:100], max_length=max_length)
        self.add_item(self.field)
        self.handler = handler

    async def on_submit(self, interaction: discord.Interaction):
        await self.handler(interaction, self.field.value)


class Match(discord.ui.View):
    def __init__(self, records: Records, game: BoardGame, players: list[int], interaction: discord.Interaction):
        super().__init__(timeout=None)
        self.records, self.game, self.players = records, game, players
        self.guild_id = interaction.guild_id
        self.latest = interaction
        self.draw_offer: int | None = None
        self.agreed: set[int] = set()
        self.over = False
        self.moved = asyncio.Event()
        self.deadline = 0.0
        self.clock: asyncio.Task | None = None
        self.reset_clock()
        self.build()

    # ---------- 畫面 ----------
    def build(self) -> None:
        self.clear_items()
        if self.over:
            self.stop()
            return
        if isinstance(self.game, Go) and self.game.scoring:
            self.button("標記死子", Style.primary, "☠️", self.press_dead)
            self.button("確認結果", Style.success, "✅", self.press_agree)
            self.button("繼續下棋", Style.secondary, "↩️", self.press_resume)
        else:
            self.button("下棋", Style.primary, "♟️", self.press_move)
            if isinstance(self.game, Go):
                self.button("虛手", Style.secondary, "🤚", self.press_pass)
            self.button("同意和棋" if self.draw_offer is not None else "提和", Style.secondary, "🤝", self.press_draw)
        self.button("認輸", Style.danger, "🏳️", self.press_resign)

    def button(self, label: str, style: Style, emoji: str, callback) -> None:
        item = discord.ui.Button(label=label, style=style, emoji=emoji)
        item.callback = callback
        self.add_item(item)

    def embed(self) -> discord.Embed:
        game = self.game
        versus = "　vs　".join(f"{game.side(i)} <@{p}>" for i, p in enumerate(self.players))
        if game.result:
            winner, reason = game.result
            state = f"🏆 {game.side(winner)} <@{self.players[winner]}> 獲勝：{reason}" if winner is not None else f"🤝 和棋：{reason}"
        else:
            state = game.status()
            if not (isinstance(game, Go) and game.scoring):
                state = f"輪到 **{game.side(game.turn)}** <@{self.players[game.turn]}>\n{state}"
            state += f"\n<t:{int(time.time() + self.deadline - time.monotonic())}:R> 時間到"
            if self.draw_offer is not None:
                state += f"\n🤝 <@{self.players[self.draw_offer]}> 提議和棋"
        embed = discord.Embed(title=f"♟️ {game.name}", description=f"{versus}\n\n{state}", color=WIN if game.result else PLAYING)
        return embed.set_image(url="attachment://board.png")

    async def show(self, interaction: discord.Interaction) -> None:
        """以這次操作更新棋盤訊息。"""
        self.latest = interaction
        self.build()
        file = image_file(self.game.render(), "board.png")
        await interaction.response.edit_message(content=None, embed=self.embed(), attachments=[file], view=self)

    # ---------- 時間 ----------
    def reset_clock(self) -> None:
        self.deadline = time.monotonic() + self.game.move_seconds
        self.moved.set()

    async def run_clock(self) -> None:
        while not self.over:
            self.moved.clear()
            try:
                await asyncio.wait_for(self.moved.wait(), max(0.0, self.deadline - time.monotonic()))
            except TimeoutError:
                if self.over or time.monotonic() < self.deadline:
                    continue
                if isinstance(self.game, Go) and self.game.scoring:
                    self.game.finish()
                else:
                    self.game.result = (1 - self.game.turn, "對方超過時限")
                self.conclude()
                self.build()
                file = image_file(self.game.render(), "board.png")
                try:
                    await self.latest.edit_original_response(embed=self.embed(), attachments=[file], view=self)
                except discord.HTTPException:
                    log.warning("無法更新棋盤訊息，結果已記錄")

    def conclude(self) -> None:
        """有結果時記錄戰績，只會執行一次。"""
        if self.game.result and not self.over:
            self.over = True
            self.moved.set()
            self.records.add(self.guild_id, self.game.name, self.players, self.game.result[0])

    # ---------- 操作 ----------
    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.user.id not in self.players:
            await whisper(interaction, "你不是這局的玩家，可以在旁邊觀戰。")
            return False
        return True

    async def turn_error(self, interaction: discord.Interaction) -> bool:
        if self.over:
            await whisper(interaction, "這局已經結束了。")
        elif isinstance(self.game, Go) and self.game.scoring:
            await whisper(interaction, "現在是確認死子的階段。")
        elif interaction.user.id != self.players[self.game.turn]:
            await whisper(interaction, "還沒輪到你。")
        else:
            return False
        return True

    async def press_move(self, interaction: discord.Interaction):
        if not await self.turn_error(interaction):
            await interaction.response.send_modal(TextModal(self.game.name, "走法", self.game.hint, self.move))

    async def move(self, interaction: discord.Interaction, text: str):
        if await self.turn_error(interaction):
            return
        try:
            self.game.play(text)
        except ValueError as error:
            await whisper(interaction, str(error))
            return
        await self.advance(interaction)

    async def press_pass(self, interaction: discord.Interaction):
        if not await self.turn_error(interaction):
            self.game.pass_turn()
            await self.advance(interaction)

    async def advance(self, interaction: discord.Interaction) -> None:
        self.draw_offer = None
        self.agreed.clear()
        self.reset_clock()
        self.conclude()
        await self.show(interaction)

    async def press_draw(self, interaction: discord.Interaction):
        me = self.players.index(interaction.user.id)
        if self.over or self.draw_offer == me:
            await whisper(interaction, "等待對方回覆。走下一步後提議就會失效。")
            return
        if self.draw_offer is None:
            self.draw_offer = me
        else:
            self.game.result = (None, "雙方同意")
            self.conclude()
        await self.show(interaction)

    async def press_resign(self, interaction: discord.Interaction):
        if self.over:
            await whisper(interaction, "這局已經結束了。")
            return
        self.game.result = (1 - self.players.index(interaction.user.id), "對方認輸")
        self.conclude()
        await self.show(interaction)

    # ---------- 圍棋計算 ----------
    async def not_scoring(self, interaction: discord.Interaction) -> bool:
        if self.over or not self.game.scoring:
            await whisper(interaction, "現在不是確認死子的階段。")
            return True
        return False

    async def press_dead(self, interaction: discord.Interaction):
        if not await self.not_scoring(interaction):
            await interaction.response.send_modal(TextModal("標記死子", "死子的座標，再輸入一次可取消", "例如 D4，會標記整塊相連的棋", self.mark_dead))

    async def mark_dead(self, interaction: discord.Interaction, text: str):
        if await self.not_scoring(interaction):
            return
        try:
            self.game.toggle_dead(text)
        except ValueError as error:
            await whisper(interaction, str(error))
            return
        await self.advance(interaction)  # 標記改變後雙方都要重新確認

    async def press_agree(self, interaction: discord.Interaction):
        if await self.not_scoring(interaction):
            return
        self.agreed.add(interaction.user.id)
        if len(self.agreed) < len(set(self.players)):
            await whisper(interaction, "已確認，等待對方確認。")
            return
        self.game.finish()
        self.conclude()
        await self.show(interaction)

    async def press_resume(self, interaction: discord.Interaction):
        if not await self.not_scoring(interaction):
            self.game.resume()
            await self.advance(interaction)


class Invite(discord.ui.View):
    def __init__(self, cog: "Boards", game: BoardGame, interaction: discord.Interaction, opponent: int | None):
        super().__init__(timeout=INVITE_SECONDS)
        self.cog, self.game, self.origin = cog, game, interaction
        self.host, self.opponent = interaction.user.id, opponent
        self.taken = False

    @discord.ui.button(label="接受", style=Style.success, emoji="✅")
    async def accept(self, interaction: discord.Interaction, _):
        user = interaction.user.id
        if self.taken or user == self.host or (self.opponent and user != self.opponent):
            await whisper(interaction, "這局已經開始了。" if self.taken else "你不能接受這個邀請。")
            return
        self.taken = True
        self.stop()
        players = [self.host, user]
        rng.shuffle(players)
        match = Match(self.cog.records, self.game, players, interaction)
        await match.show(interaction)
        match.clock = self.cog.keep(match.run_clock())

    @discord.ui.button(label="取消", style=Style.secondary)
    async def cancel(self, interaction: discord.Interaction, _):
        if self.taken or interaction.user.id not in (self.host, self.opponent):
            await whisper(interaction, "只有被邀請的人和開局者可以取消。")
            return
        self.taken = True
        self.stop()
        embed = discord.Embed(title=f"♟️ {self.game.name}", description="邀請已取消。", color=LOSE)
        await interaction.response.edit_message(content=None, embed=embed, view=None)

    async def on_timeout(self):
        embed = discord.Embed(title=f"♟️ {self.game.name}", description="邀請已過期。", color=LOSE)
        try:
            await self.origin.edit_original_response(content=None, embed=embed, view=None)
        except discord.HTTPException:
            log.warning("無法更新邀請訊息")


@app_commands.guild_only()
class Boards(commands.Cog):
    chess = app_commands.Group(name="下棋", description="和其他成員下西洋棋、象棋、圍棋或暗棋", guild_only=True)

    def __init__(self, bot):
        self.records = Records(bot.wallet)
        self.tasks: set[asyncio.Task] = set()

    def keep(self, coroutine) -> asyncio.Task:
        task = asyncio.create_task(coroutine)
        self.tasks.add(task)
        task.add_done_callback(self.tasks.discard)
        return task

    async def cog_unload(self):
        for task in list(self.tasks):
            task.cancel()

    async def invite(self, interaction: discord.Interaction, game: BoardGame, opponent: discord.Member | None) -> None:
        if opponent and (opponent.bot or opponent.id == interaction.user.id):
            await whisper(interaction, "不能和自己或機器人對戰。")
            return
        target = f"邀請 {opponent.mention}" if opponent else "徵求對手，任何人都能接受"
        embed = discord.Embed(
            title=f"♟️ {game.name}",
            description=f"{interaction.user.mention} {target}\n先後手隨機決定，每步限時 {game.move_seconds // 60} 分鐘",
            color=PLAYING,
        )
        view = Invite(self, game, interaction, opponent.id if opponent else None)
        await interaction.response.send_message(
            content=opponent.mention if opponent else None, embed=embed, view=view,
            allowed_mentions=discord.AllowedMentions(users=[opponent] if opponent else False),
        )

    @chess.command(name="西洋棋", description="和其他成員下西洋棋")
    @app_commands.rename(opponent="對手")
    @app_commands.describe(opponent="不填則任何人都能接受")
    async def western(self, interaction: discord.Interaction, opponent: discord.Member | None = None):
        await self.invite(interaction, WesternChess(), opponent)

    @chess.command(name="象棋", description="和其他成員下象棋")
    @app_commands.rename(opponent="對手")
    @app_commands.describe(opponent="不填則任何人都能接受")
    async def xiangqi(self, interaction: discord.Interaction, opponent: discord.Member | None = None):
        await self.invite(interaction, Xiangqi(), opponent)

    @chess.command(name="圍棋", description="和其他成員下圍棋")
    @app_commands.rename(opponent="對手", size="路數")
    @app_commands.describe(opponent="不填則任何人都能接受", size="預設 19 路")
    async def go(self, interaction: discord.Interaction, opponent: discord.Member | None = None, size: Literal[9, 13, 19] = 19):
        await self.invite(interaction, Go(size), opponent)

    @chess.command(name="暗棋", description="和其他成員下暗棋")
    @app_commands.rename(opponent="對手")
    @app_commands.describe(opponent="不填則任何人都能接受")
    async def banqi(self, interaction: discord.Interaction, opponent: discord.Member | None = None):
        await self.invite(interaction, Banqi(), opponent)

    @app_commands.command(name="戰績", description="查看自己或其他成員的棋類戰績")
    @app_commands.rename(member="成員")
    async def record(self, interaction: discord.Interaction, member: discord.Member | None = None):
        target = member or interaction.user
        rows = self.records.of(interaction.guild_id, target.id)
        text = "\n".join(f"{game}：{w} 勝 {l} 敗 {d} 和" for game, w, l, d in rows) or "還沒有對局紀錄。"
        embed = discord.Embed(title="📊 戰績", description=f"{target.mention}\n\n{text}", color=PLAYING)
        await interaction.response.send_message(embed=embed)


async def setup(bot):
    await bot.add_cog(Boards(bot))
