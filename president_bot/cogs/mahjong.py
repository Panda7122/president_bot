import asyncio
import logging
import time
from typing import Literal

import discord
from discord import app_commands
from discord.ext import commands

from ..games.mahjong import computer, image
from ..games.mahjong.riichi import Riichi
from ..games.mahjong.table import Game, Win, describe
from ..games.mahjong.taiwan import Taiwan
from ..games.mahjong.tiles import NAMES, WINDS, kind
from .boards import Records, whisper
from .casino import LOSE, PLAYING, WIN, image_file

log = logging.getLogger(__name__)
Style = discord.ButtonStyle
LENGTHS = {"一局": 0, "一圈（東風戰）": 1, "兩圈（半莊戰）": 2}


class HandPanel(discord.ui.View):
    """只有自己看得到的手牌與操作介面，輪到自己時會自動更新。"""

    def __init__(self, table: "MahjongTable", seat: int, interaction: discord.Interaction):
        super().__init__(timeout=None)
        self.table, self.seat = table, seat
        self.interaction = interaction  # 最近一次互動，15 分鐘內可以用來更新畫面
        self.choosing_riichi = False
        self.shown = None
        self.build()

    def state(self):
        """畫面內容有變化時才需要重新傳送。"""
        game = self.table.round
        options = self.options()
        return id(game), game.hands[self.seat][:], options, options and game.step, self.table.over, bool(game.result)

    def options(self) -> list:
        game = self.table.round
        return game.options[self.seat] if self.seat in game.waiting() else []

    def button(self, label: str, style: Style, action=None, callback=None) -> None:
        item = discord.ui.Button(label=label, style=style)

        async def press(interaction: discord.Interaction):
            await self.act(interaction, action, self.step)

        item.callback = callback or press
        self.add_item(item)

    def build(self) -> None:
        game = self.table.round
        self.clear_items()
        self.step, self.shown = game.step, self.state()
        if self.table.over:
            self.stop()
            return
        options = self.options()
        self.choosing_riichi = self.choosing_riichi and any(a[0] == "riichi" for a in options)
        verb = "riichi" if self.choosing_riichi else "discard"
        tiles = [a for a in options if a[0] == verb]
        if tiles:
            select = discord.ui.Select(
                placeholder="選擇立直要打出的牌" if self.choosing_riichi else "選擇要打出的牌，選了就會打出",
                options=[discord.SelectOption(label=NAMES[k], value=str(k)) for _, k in tiles],
            )

            async def choose(interaction: discord.Interaction):
                await self.act(interaction, (verb, int(select.values[0])), self.step)

            select.callback = choose
            self.add_item(select)
        offered = game.offered[1] if game.offered else None
        for action in options:
            if action[0] not in ("discard", "riichi"):
                style = {"win": Style.danger, "pass": Style.secondary}.get(action[0], Style.primary)
                self.button(describe(action, offered), style, action)
        if any(a[0] == "riichi" for a in options):
            self.button("取消立直" if self.choosing_riichi else "立直", Style.danger, callback=self.toggle_riichi)
        if tiles and game.drawn is not None and (verb, kind(game.drawn)) in tiles:
            self.button(f"打出剛摸的{NAMES[kind(game.drawn)]}", Style.success, (verb, kind(game.drawn)))
        self.button("重新整理", Style.secondary, callback=self.refresh)

    def content(self, note: str = "") -> str:
        game = self.table.round
        if self.table.over:
            return "這場已經結束了。"
        if game.result:
            head = "這一局結束了，稍後開始下一局。"
        elif not self.options():
            head = "等待其他人…"
        elif game.offered:
            source, tile = game.offered
            head = f"**{self.table.name(source)} {'加槓' if game.robbing else '打出'} {NAMES[kind(tile)]}**，<t:{int(self.table.until)}:R> 自動略過"
        else:
            head = f"**輪到你了！** <t:{int(self.table.until)}:R> 自動打出"
        lines = [f"你是{WINDS[game.wind(self.seat)]}家，{game.scores[self.seat]:,} 點", head]
        if waits := game.waits(self.seat):
            lines.append("聽牌：" + "、".join(NAMES[k] for k in waits))
            if isinstance(game, Riichi) and game.furiten(self.seat):
                lines.append("⚠️ 振聽中，只能自摸")
        return "\n".join([*lines, note]).strip()

    def files(self) -> list[discord.File]:
        return [image_file(image.draw_hand(self.table.round, self.seat), "hand.png")]

    async def act(self, interaction: discord.Interaction, action, step: int) -> None:
        game, note = self.table.round, ""
        self.table.present(self.seat)
        if game.step != step:
            note = "⚠️ 局面已經改變，請重新選擇。"
        else:
            try:
                game.act(self.seat, action)
                self.table.changed.set()
            except ValueError as error:
                note = f"⚠️ {error}"
        await self.refresh(interaction, note)

    async def toggle_riichi(self, interaction: discord.Interaction):
        self.choosing_riichi = not self.choosing_riichi
        await self.refresh(interaction)

    async def refresh(self, interaction: discord.Interaction, note: str = "") -> None:
        self.table.present(self.seat)
        self.interaction = interaction
        self.build()
        await interaction.response.edit_message(content=self.content(note), attachments=self.files(), view=self)

    async def push(self) -> None:
        """局面改變時主動更新。"""
        if self.shown == self.state() or self.interaction.is_expired():
            return
        self.choosing_riichi = False
        self.build()
        try:
            await self.interaction.edit_original_response(content=self.content(), attachments=self.files(), view=self)
        except discord.HTTPException:
            log.warning("無法更新麻將手牌")


class MahjongTable(discord.ui.View):
    LOBBY_SECONDS = 180.0
    TURN_SECONDS = 30.0
    AUTO_SECONDS = 1.2  # 電腦與代打的思考時間，也避免太頻繁更新訊息
    RESULT_SECONDS = 15.0

    def __init__(self, records: Records, interaction: discord.Interaction, rules, laps: int):
        super().__init__(timeout=None)
        self.records, self.origin = records, interaction
        self.rules, self.laps = rules, laps
        self.players: list[int | None] = [interaction.user.id]  # None 是電腦
        self.game: Game | None = None
        self.over = self.started = self.abandoned = False
        self.note = self.title = ""
        self.message: discord.PartialMessage | None = None
        self.changed = asyncio.Event()
        self.until = time.time() + self.LOBBY_SECONDS
        self.slow = [0] * 4  # 連續逾時次數
        self.panels: dict[int, HandPanel] = {}
        self.button("加入", Style.primary, self.press_join)
        self.button("開始（電腦補位）", Style.success, self.press_start)

    @property
    def round(self):
        return self.game.round

    def button(self, label: str, style: Style, callback) -> None:
        item = discord.ui.Button(label=label, style=style)
        item.callback = callback
        self.add_item(item)

    def name(self, seat: int) -> str:
        user = self.players[seat]
        return f"<@{user}>" if user else f"電腦{WINDS[seat]}"

    # ---------- 按鈕 ----------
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
        if interaction.user.id != self.players[0]:
            await whisper(interaction, "只有開局的人可以開始。")
        else:
            self.started = True
            self.changed.set()
            await interaction.response.defer()

    async def press_hand(self, interaction: discord.Interaction):
        if interaction.user.id not in self.players:
            await whisper(interaction, "你不在這局，可以在旁邊觀戰。")
        elif self.over:
            await whisper(interaction, "這場已經結束了。")
        else:
            seat = self.players.index(interaction.user.id)
            self.present(seat)
            panel = self.panels[seat] = HandPanel(self, seat, interaction)
            await interaction.response.send_message(panel.content(), files=panel.files(), view=panel, ephemeral=True)

    # ---------- 畫面 ----------
    def lobby(self) -> discord.Embed:
        people = "\n".join(self.name(s) for s in range(len(self.players)))
        length = next(k for k, v in LENGTHS.items() if v == self.laps)
        text = f"{length}，滿 4 人自動開始\n<t:{int(self.until)}:R> 截止\n\n{people}"
        return discord.Embed(title=f"🀄 {self.rules.name}", description=text, color=PLAYING)

    def describe_win(self, win: Win) -> str:
        how = "自摸" if win.source is None else f"胡 {self.name(win.source)} 打出的"
        return f"🏆 **{self.name(win.seat)}** {how} {NAMES[kind(win.tile)]}　**{win.title}**\n{'、'.join(win.lines)}"

    def embed(self) -> discord.Embed:
        game, scores = self.round, self.game.scores
        color, parts = PLAYING, []
        if self.over:
            ranking = self.game.ranking()
            medals = ("🥇", "🥈", "🥉", "▫️")
            parts.append("沒有人在操作，這場取消，不計入戰績。" if self.abandoned else "**整場結束**")
            parts.append("\n".join(f"{medals[i]} {self.name(s)}　{scores[s]:,} 點" for i, s in enumerate(ranking)))
            color = LOSE if self.abandoned else WIN
        if game.result:
            result = game.result
            parts += [self.describe_win(w) for w in result.wins] or ["🌫️ 流局" + (
                "，聽牌：" + ("、".join(self.name(s) for s in result.tenpai) or "無") if isinstance(game, Riichi) else "")]
            parts.append("\n".join(f"{self.name(s)}　{d:+,}" for s, d in enumerate(result.deltas) if d))
        elif not self.over:
            if game.offered:
                parts.append(f"{self.name(game.offered[0])} 打出 **{NAMES[kind(game.offered[1])]}**，等待其他人決定，<t:{int(self.until)}:R> 截止")
            else:
                parts.append(f"輪到 {self.name(game.turn)}，<t:{int(self.until)}:R> 自動打出")
            parts.append(self.note)
        if not self.over:
            rows = []
            for i in range(4):
                seat = (game.dealer + i) % 4
                tags = ["莊家"] * (i == 0) + ["立直"] * bool(isinstance(game, Riichi) and game.riichi[seat]) + ["代打中"] * self.away(seat)
                rows.append(f"{WINDS[i]}　{self.name(seat)}　{scores[seat]:,} 點" + (f"　`{'・'.join(tags)}`" if tags else ""))
            if game.sticks:
                rows.append(f"場上立直棒 {game.sticks} 支")
            parts.append("\n".join(rows))
        embed = discord.Embed(title=f"🀄 {self.rules.name}　{self.title}", description="\n\n".join(p for p in parts if p), color=color)
        return embed.set_image(url="attachment://table.png")

    async def redraw(self) -> None:
        files = [image_file(image.draw_table(self.round), "table.png")] if self.game else []
        try:
            await self.message.edit(embed=self.embed() if self.game else self.lobby(), attachments=files, view=self)
        except discord.HTTPException:
            log.warning("無法更新麻將訊息")

    async def show(self) -> None:
        await asyncio.gather(self.redraw(), *(panel.push() for panel in list(self.panels.values())))

    # ---------- 進行 ----------
    def present(self, seat: int) -> None:
        self.slow[seat] = 0

    def away(self, seat: int) -> bool:
        """連續逾時兩次就先由系統代打，本人一按按鈕就恢復。"""
        return self.players[seat] is not None and self.slow[seat] >= 2

    def automatic(self, seat: int) -> bool:
        options = self.round.options[seat]
        # 立直後摸到沒用的牌，只有一種選擇，不必等
        return self.players[seat] is None or self.away(seat) or len(options) == 1

    def decide(self, seat: int):
        return computer.choose(self.round, seat) if self.players[seat] is None else self.round.auto(seat)

    async def wait(self, seconds: float) -> bool:
        try:
            await asyncio.wait_for(self.changed.wait(), max(0.0, seconds))
            return True
        except TimeoutError:
            return False

    def act_for(self, seats: list[int], step: int) -> list[int]:
        """替還沒決定的座位執行動作，回傳實際處理的座位。"""
        done = []
        for seat in seats:
            if self.round.step == step and seat in self.round.waiting():
                self.round.act(seat, self.decide(seat))
                done.append(seat)
        return done

    async def play_round(self) -> None:
        game, drawn_step = self.round, -1
        self.title = self.game.title  # 結算時 game 已經進到下一局
        while not game.result:
            self.changed.clear()
            step = game.step
            if step != drawn_step:
                # 電腦對別人的牌立刻決定，只有真的需要等人時才更新畫面
                if game.offered and self.act_for([s for s in game.waiting() if self.automatic(s)], step) and game.step != step:
                    continue
                self.until = time.time() + self.TURN_SECONDS
                drawn_step = step
                await self.show()
                if game.step != step:
                    continue
            automatic = [s for s in game.waiting() if self.automatic(s)]
            if automatic:
                await asyncio.sleep(self.AUTO_SECONDS)
                self.act_for(automatic, step)
                continue
            if not await self.wait(self.until - time.time()):
                late = [s for s in game.waiting() if self.players[s]]
                for seat in late:
                    self.slow[seat] += 1
                self.act_for(late, step)
                self.note = "⏰ " + "、".join(self.name(s) for s in late) + " 逾時，已自動處理"
                if all(self.away(s) for s, user in enumerate(self.players) if user):
                    self.abandoned = True
                    return
            elif game.step != step:
                self.note = ""

    async def run(self) -> None:
        await self.origin.response.send_message(embed=self.lobby(), view=self)
        # 一場會超過 15 分鐘，互動權杖會過期，所以改用機器人的身分編輯訊息
        sent = await self.origin.original_response()
        channel = self.origin.client.get_partial_messageable(self.origin.channel_id)
        self.message = channel.get_partial_message(sent.id)
        while not self.started and await self.wait(self.until - time.time()):
            self.changed.clear()
            if not self.started:
                await self.redraw()
        self.clear_items()
        if not self.started:
            self.stop()
            embed = discord.Embed(title=f"🀄 {self.rules.name}", description="人數不足，已取消。", color=LOSE)
            await self.message.edit(embed=embed, view=None)
            return
        self.players += [None] * (4 - len(self.players))
        self.game = Game(self.rules, self.laps)
        self.button("看手牌／出牌", Style.primary, self.press_hand)
        try:
            while True:
                await self.play_round()
                if self.abandoned:
                    break
                self.note = ""
                finished = self.round
                self.game.advance()
                if self.game.over:
                    break
                following, self.game.round = self.game.round, finished
                await self.show()
                await asyncio.sleep(self.RESULT_SECONDS)
                self.game.round = following
        finally:
            self.over = True
            self.clear_items()
            self.stop()
        if not self.abandoned and None not in self.players:
            self.records.add(self.origin.guild_id, self.rules.name, self.players, self.game.ranking()[0])
        await self.show()


@app_commands.guild_only()
class Mahjong(commands.Cog):
    def __init__(self, bot):
        self.records = Records(bot.wallet)

    @app_commands.command(name="麻將", description="4 人的台灣麻將或日本麻將，人數不足可由電腦補位")
    @app_commands.rename(rules="規則", length="長度")
    @app_commands.describe(length="預設打一圈")
    async def mahjong(
        self, interaction: discord.Interaction, rules: Literal["台灣麻將", "日本麻將"],
        length: Literal["一局", "一圈（東風戰）", "兩圈（半莊戰）"] = "一圈（東風戰）",
    ):
        await MahjongTable(self.records, interaction, Taiwan if rules == "台灣麻將" else Riichi, LENGTHS[length]).run()


async def setup(bot):
    await bot.add_cog(Mahjong(bot))
