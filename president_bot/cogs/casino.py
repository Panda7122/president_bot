import asyncio
import io
import logging
from typing import Literal

import discord
from discord import app_commands
from discord.ext import commands

from ..games import animation, blackjack, card_image, wheel_image
from ..games import casino as rules
from ..wallet import InsufficientFunds

log = logging.getLogger(__name__)

WIN, LOSE, PLAYING = 0x2ECC71, 0xE74C3C, 0x3498DB
MAX_BET = 1_000_000
Bet = app_commands.Range[int, 1, MAX_BET]


def result_embed(title: str, body: str, bet: int, paid: int, balance: int) -> discord.Embed:
    net = paid - bet
    outcome = f"贏得 **{net:,}** 元" if net > 0 else f"損失 **{-net:,}** 元" if net < 0 else "退回賭注，不賺不賠"
    embed = discord.Embed(title=title, description=f"{body}\n\n{outcome}", color=WIN if net >= 0 else LOSE)
    embed.set_footer(text=f"賭注 {bet:,}｜餘額 {balance:,}")
    return embed


def image_file(data: bytes, name: str) -> discord.File:
    return discord.File(io.BytesIO(data), name)


async def pause(seconds: float) -> None:
    """動畫的停頓，獨立出來方便測試時略過。"""
    await asyncio.sleep(seconds)


class BetView(discord.ui.View):
    """需要玩家逐步操作的遊戲。只有下注者能按，且只會結算一次。"""

    title = ""

    def __init__(self, wallet, interaction: discord.Interaction, bet: int, timeout: float | None = 120):
        super().__init__(timeout=timeout)
        self.wallet = wallet
        self.bet = bet
        self.guild_id = interaction.guild_id
        self.user_id = interaction.user.id
        # 編輯訊息的權杖只有 15 分鐘效期，所以每次操作都換成最新的
        self.latest = interaction
        self.finished = False
        # 加倍時會多一筆同額的賭注
        self.channel_id = interaction.channel_id
        self.bet_ids = [wallet.place_bet(self.guild_id, self.user_id, bet, self.title, self.channel_id)]

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.user.id != self.user_id:
            await interaction.response.send_message("這不是你的遊戲。", ephemeral=True)
            return False
        if self.finished:
            await interaction.response.defer()
            return False
        self.latest = interaction
        return True

    def pictures(self) -> list[discord.File]:
        """隨訊息附上的圖片，每次更新都會重新產生。"""
        return []

    async def start(self, embed: discord.Embed) -> None:
        try:
            await self.latest.response.send_message(embed=embed, files=self.pictures(), view=self)
        except BaseException:
            self.finished = True
            self.stop()
            for bet_id in self.bet_ids:
                self.wallet.settle(bet_id, self.bet)
            raise

    def finish(self, multiplier: int, body: str) -> discord.Embed:
        """結算並停用按鈕。這裡沒有 await，連點也不會重複結算。"""
        self.finished = True
        paid = rules.payout(self.bet, multiplier)
        for bet_id in self.bet_ids:
            self.wallet.settle(bet_id, paid)
        for item in self.children:
            item.disabled = True
        self.stop()
        balance = self.wallet.balance(self.guild_id, self.user_id)
        return result_embed(self.title, body, self.bet * len(self.bet_ids), paid * len(self.bet_ids), balance)

    def timeout_result(self) -> discord.Embed:
        raise NotImplementedError

    async def on_timeout(self) -> None:
        if self.finished:
            return
        embed = self.timeout_result()
        try:
            await self.latest.edit_original_response(embed=embed, attachments=self.pictures(), view=self)
        except discord.HTTPException:
            log.warning("逾時後無法更新遊戲訊息，賭注已結算")


class MinesView(BetView):
    title = "💣 採地雷"

    def __init__(self, wallet, interaction, bet: int, mine_count: int):
        super().__init__(wallet, interaction, bet)
        self.game = rules.Mines(mine_count)
        self.cells = []
        for cell in range(rules.MINES_CELLS):
            button = discord.ui.Button(label="\u200b", row=cell // 5)
            button.callback = self.make_callback(cell)
            self.cells.append(button)
            self.add_item(button)
        self.cash = discord.ui.Button(label="收手", style=discord.ButtonStyle.success, row=4, disabled=True)
        self.cash.callback = self.cash_out
        self.add_item(self.cash)

    def embed(self) -> discord.Embed:
        m = self.game.multiplier
        return discord.Embed(
            title=self.title,
            description=f"地雷 {self.game.mine_count} 顆｜已翻開 {len(self.game.opened)} 格\n"
            f"目前 **{rules.fmt(m)}**，可拿回 **{rules.payout(self.bet, m):,}** 元\n"
            f"再翻一格安全：**{rules.fmt(self.game.multiplier_at(len(self.game.opened) + 1))}**",
            color=PLAYING,
        )

    def reveal(self) -> None:
        for cell, button in enumerate(self.cells):
            if cell in self.game.mines:
                button.label, button.emoji = None, "💥" if cell == self.game.exploded else "💣"
                if cell == self.game.exploded:
                    button.style = discord.ButtonStyle.danger

    def make_callback(self, cell: int):
        async def callback(interaction: discord.Interaction):
            if cell in self.game.opened:
                await interaction.response.defer()
                return
            if not self.game.open(cell):
                self.reveal()
                embed = self.finish(0, "踩到地雷了！")
            else:
                button = self.cells[cell]
                button.label, button.emoji = None, "💎"
                button.style, button.disabled = discord.ButtonStyle.primary, True
                self.cash.disabled = False
                if self.game.completed:
                    self.reveal()
                    embed = self.finish(self.game.multiplier, f"全部安全！以 {rules.fmt(self.game.multiplier)} 結算")
                else:
                    embed = self.embed()
            await interaction.response.edit_message(embed=embed, view=self)

        return callback

    async def cash_out(self, interaction: discord.Interaction):
        self.reveal()
        embed = self.finish(self.game.multiplier, f"成功收手，以 {rules.fmt(self.game.multiplier)} 結算")
        await interaction.response.edit_message(embed=embed, view=self)

    def timeout_result(self):
        self.reveal()
        return self.finish(self.game.multiplier, f"逾時未操作，自動以 {rules.fmt(self.game.multiplier)} 結算")


class ElevatorView(BetView):
    title = "🛗 電梯"

    def __init__(self, wallet, interaction, bet: int):
        super().__init__(wallet, interaction, bet)
        self.floor = 1
        self.moving = False

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if self.moving and interaction.user.id == self.user_id:
            await interaction.response.defer()
            return False
        return await super().interaction_check(interaction)

    def embed(self) -> discord.Embed:
        m = rules.elevator_multiplier(self.floor)
        return discord.Embed(
            title=self.title,
            description=f"目前在 **{self.floor} 樓**，倍率 **{rules.fmt(m)}**，可拿回 **{rules.payout(self.bet, m):,}** 元\n"
            f"再上一層：成功率 {rules.ELEVATOR_CHANCES[self.floor - 1]}%，"
            f"倍率升至 {rules.fmt(rules.elevator_multiplier(self.floor + 1))}",
            color=PLAYING,
        )

    @discord.ui.button(label="繼續上樓", style=discord.ButtonStyle.primary, emoji="⬆️")
    async def up(self, interaction: discord.Interaction, _):
        # 先決定並結算結果再播動畫，期間不接受其他操作
        self.moving = True
        start = self.floor
        if not rules.ride_elevator(start):
            embed = self.finish(0, f"💥 電梯在 {start} 樓往上時故障了！")
        else:
            self.floor += 1
            if self.floor == rules.ELEVATOR_TOP:
                m = rules.elevator_multiplier(self.floor)
                embed = self.finish(m, f"抵達頂樓！以 {rules.fmt(m)} 結算")
            else:
                embed = self.embed()
        try:
            for item in self.children:
                item.disabled = True
            moving = discord.Embed(
                title=self.title, description=f"# {start} ⬆️ {start + 1}\n電梯上升中…", color=PLAYING
            )
            await interaction.response.edit_message(embed=moving, view=self)
            await pause(1.2)
        finally:
            self.moving = False
            if not self.finished:
                for item in self.children:
                    item.disabled = False
        await interaction.edit_original_response(embed=embed, view=self)

    @discord.ui.button(label="離開", style=discord.ButtonStyle.success, emoji="🚪")
    async def leave(self, interaction: discord.Interaction, _):
        m = rules.elevator_multiplier(self.floor)
        embed = self.finish(m, f"在 {self.floor} 樓離開，以 {rules.fmt(m)} 結算")
        await interaction.response.edit_message(embed=embed, view=self)

    def timeout_result(self):
        m = rules.elevator_multiplier(self.floor)
        return self.finish(m, f"逾時未操作，自動在 {self.floor} 樓離開，以 {rules.fmt(m)} 結算")


class BlackjackView(BetView):
    title = "♠️ 21 點"

    def __init__(self, wallet, interaction, bet: int):
        super().__init__(wallet, interaction, bet)
        self.game = blackjack.Blackjack()
        self.shown = 1  # 莊家已翻開的張數

    def pictures(self):
        dealer = self.game.dealer[: self.shown]
        hidden = [None] * (len(dealer) < 2)
        mine = self.game.player
        rows = [(f"莊家 {blackjack.total(dealer)}", dealer + hidden), (f"你 {blackjack.total(mine)}", mine)]
        return [image_file(card_image.draw_rows(rows), "cards.png")]

    def embed(self) -> discord.Embed:
        dealer = blackjack.total(self.game.dealer[: self.shown])
        text = f"莊家 **{dealer}** 點｜你 **{blackjack.total(self.game.player)}** 點"
        return discord.Embed(title=self.title, description=text, color=PLAYING).set_image(url="attachment://cards.png")

    def conclude(self) -> discord.Embed:
        """玩家不再要牌，由莊家補牌並結算。"""
        mine = blackjack.total(self.game.player)
        if mine <= 21 and not self.game.dealt_natural:
            self.game.dealer_play()
        m = self.game.multiplier()
        if mine > 21:
            reason = "你爆牌了！"
        elif m == blackjack.NATURAL:
            reason = "Blackjack！"
        elif blackjack.is_natural(self.game.dealer) and m == blackjack.LOSE:
            reason = "莊家 Blackjack！"
        elif blackjack.total(self.game.dealer) > 21:
            reason = "莊家爆牌！"
        else:
            reason = {blackjack.WIN: "你贏了！", blackjack.PUSH: "平手", blackjack.LOSE: "莊家獲勝"}[m]
        self.shown = len(self.game.dealer)
        text = f"莊家 **{blackjack.total(self.game.dealer)}** 點｜你 **{mine}** 點\n**{reason}**"
        return self.finish(m, text).set_image(url="attachment://cards.png")

    async def open(self) -> None:
        await self.start(self.conclude() if self.game.dealt_natural else self.embed())

    async def showdown(self, interaction: discord.Interaction) -> None:
        """先結算，再逐張翻開莊家的牌。"""
        result = self.conclude()
        last = self.shown
        if blackjack.total(self.game.player) > 21:
            await interaction.response.edit_message(embed=result, attachments=self.pictures(), view=self)
            return
        self.shown = 1
        await interaction.response.edit_message(embed=self.embed(), attachments=self.pictures(), view=self)
        for self.shown in range(2, last):
            await pause(0.9)
            try:
                await interaction.edit_original_response(embed=self.embed(), attachments=self.pictures(), view=self)
            except discord.HTTPException:
                log.warning("動畫更新失敗，直接顯示結果")
                break
        await pause(0.9)
        self.shown = last
        await interaction.edit_original_response(embed=result, attachments=self.pictures(), view=self)

    @discord.ui.button(label="要牌", style=discord.ButtonStyle.primary, emoji="🃏")
    async def hit(self, interaction: discord.Interaction, _):
        points = self.game.hit()
        self.double.disabled = True
        if points >= 21:
            await self.showdown(interaction)
        else:
            await interaction.response.edit_message(embed=self.embed(), attachments=self.pictures(), view=self)

    @discord.ui.button(label="停牌", style=discord.ButtonStyle.success, emoji="✋")
    async def stand(self, interaction: discord.Interaction, _):
        await self.showdown(interaction)

    @discord.ui.button(label="加倍", style=discord.ButtonStyle.danger, emoji="💰")
    async def double(self, interaction: discord.Interaction, _):
        if len(self.game.player) != 2:
            await interaction.response.defer()
            return
        try:
            self.bet_ids.append(self.wallet.place_bet(self.guild_id, self.user_id, self.bet, self.title, self.channel_id))
        except InsufficientFunds as error:
            await interaction.response.send_message(f"無法加倍：{error}", ephemeral=True)
            return
        self.game.hit()
        await self.showdown(interaction)

    def timeout_result(self):
        embed = self.conclude()
        embed.description = f"逾時未操作，自動停牌\n\n{embed.description}"
        return embed


@app_commands.guild_only()
class Casino(commands.Cog):
    def __init__(self, bot):
        self.wallet = bot.wallet

    async def instant(self, interaction, title: str, bet: int, play) -> None:
        """立即開獎的遊戲。play 回傳 (派彩, 結果說明, 動畫)。

        播動畫前就先結算，動畫中斷也不影響輸贏。
        """
        guild, user = interaction.guild_id, interaction.user.id
        bet_id = self.wallet.place_bet(guild, user, bet, title, interaction.channel_id)
        try:
            paid, body, frames = play()
        except Exception:
            self.wallet.settle(bet_id, bet)
            raise
        self.wallet.settle(bet_id, paid)
        result = result_embed(title, body, bet, paid, self.wallet.balance(guild, user))

        for i, (text, seconds) in enumerate(frames):
            embed = discord.Embed(title=title, description=text, color=PLAYING)
            if i == 0:
                await interaction.response.send_message(embed=embed)
            else:
                try:
                    await interaction.edit_original_response(embed=embed)
                except discord.HTTPException:
                    log.warning("動畫更新失敗，直接顯示結果")
                    break
            await pause(seconds)
        await interaction.edit_original_response(embed=result)

    @app_commands.command(name="擲硬幣", description="猜正反面，猜中得 2 倍")
    @app_commands.rename(bet="賭注", side="選擇")
    async def coin(self, interaction: discord.Interaction, bet: Bet, side: Literal["正面", "反面"]):
        def play():
            result = rules.flip_coin()
            return (bet * 2 if result == side else 0), f"# 🪙 {result}\n你猜的是{side}", animation.coin()

        await self.instant(interaction, "🪙 擲硬幣", bet, play)

    @app_commands.command(name="拉霸", description="3×3 拉霸，直、橫、斜共 8 條線，連線越多賺越多")
    @app_commands.rename(bet="賭注")
    async def slots(self, interaction: discord.Interaction, bet: Bet):
        def play():
            grid = rules.spin_slots()
            lines = [f"{s * 3} {rules.fmt(rules.SLOT_SYMBOLS[s][1])}" for s in rules.slots_wins(grid)]
            m = rules.slots_multiplier(grid)
            summary = "\n".join(lines) + f"\n合計 **{rules.fmt(m)}**" if lines else "沒有連線"
            return rules.payout(bet, m), f"{animation.slots_grid(grid)}\n{summary}", animation.slots(grid)

        await self.instant(interaction, "🎰 拉霸", bet, play)

    @app_commands.command(name="彈珠台", description="彈珠落下，越靠兩側倍率越高")
    @app_commands.rename(bet="賭注")
    async def plinko(self, interaction: discord.Interaction, bet: Bet):
        def play():
            path = rules.drop_ball()
            slot = sum(path)
            m = rules.PLINKO_BINS[slot]
            body = f"{animation.plinko_board(path, len(path))}\n落入第 {slot + 1} 格：**{rules.fmt(m)}**"
            return rules.payout(bet, m), body, animation.plinko(path)

        await self.instant(interaction, "📍 彈珠台", bet, play)

    @app_commands.command(name="幸運轉盤", description="轉動轉盤，最高 10 倍")
    @app_commands.rename(bet="賭注")
    async def wheel(self, interaction: discord.Interaction, bet: Bet):
        title, guild, user = "🎡 幸運轉盤", interaction.guild_id, interaction.user.id
        bet_id = self.wallet.place_bet(guild, user, bet, title, interaction.channel_id)
        m = rules.spin_wheel()
        paid = rules.payout(bet, m)
        self.wallet.settle(bet_id, paid)
        result = result_embed(title, f"# {rules.fmt(m) if m else '槓龜'}", bet, paid, self.wallet.balance(guild, user))
        await interaction.response.defer()
        gif, still = await asyncio.to_thread(wheel_image.spin_lucky, m)
        embed = discord.Embed(title=title, description="轉動中…", color=PLAYING).set_image(url="attachment://wheel.gif")
        try:
            await interaction.edit_original_response(embed=embed, attachments=[image_file(gif, "wheel.gif")])
            await pause(wheel_image.SPIN_SECONDS + 1)
        except discord.HTTPException:
            log.warning("動畫更新失敗，直接顯示結果")
        result.set_image(url="attachment://wheel.png")
        await interaction.edit_original_response(embed=result, attachments=[image_file(still, "wheel.png")])

    @app_commands.command(name="百家樂", description="押注閒家、莊家或和局，可同時押多項")
    @app_commands.rename(player="閒家", banker="莊家", tie="和局")
    @app_commands.describe(player="1 賠 1", banker="1 賠 0.95", tie="1 賠 8")
    async def baccarat(
        self,
        interaction: discord.Interaction,
        player: app_commands.Range[int, 0, MAX_BET] = 0,
        banker: app_commands.Range[int, 0, MAX_BET] = 0,
        tie: app_commands.Range[int, 0, MAX_BET] = 0,
    ):
        total = player + banker + tie
        if total == 0:
            await interaction.response.send_message("請至少押注一項。", ephemeral=True)
            return

        def play():
            result = rules.play_baccarat()
            body = f"{animation.baccarat_table(result.player, result.banker)}\n結果：**{result.winner}**"
            paid = rules.baccarat_payout(result.winner, player, banker, tie)
            return paid, body, animation.baccarat(result)

        await self.instant(interaction, "🃏 百家樂", total, play)

    @app_commands.command(name="採地雷", description="翻開安全格累積倍率，踩到地雷就全輸")
    @app_commands.rename(bet="賭注", mine_count="地雷數")
    @app_commands.describe(mine_count="20 格中藏幾顆地雷（1–19，預設 4），越多越危險，倍率也越高")
    async def mines(
        self,
        interaction: discord.Interaction,
        bet: Bet,
        mine_count: app_commands.Range[int, 1, rules.MINES_CELLS - 1] = 4,
    ):
        view = MinesView(self.wallet, interaction, bet, mine_count)
        await view.start(view.embed())

    @app_commands.command(name="21點", description="Blackjack：比莊家更接近 21 點，但不能超過")
    @app_commands.rename(bet="賭注")
    async def blackjack(self, interaction: discord.Interaction, bet: Bet):
        await BlackjackView(self.wallet, interaction, bet).open()

    @app_commands.command(name="電梯", description="逐層往上，越高倍率越高，故障就全輸")
    @app_commands.rename(bet="賭注")
    async def elevator(self, interaction: discord.Interaction, bet: Bet):
        view = ElevatorView(self.wallet, interaction, bet)
        await view.start(view.embed())


async def setup(bot):
    await bot.add_cog(Casino(bot))
