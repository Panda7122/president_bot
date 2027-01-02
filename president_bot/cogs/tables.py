"""多人桌遊類賭場遊戲：輪盤、吹牛、射龍門。"""

import asyncio
import time

import discord
from discord import app_commands
from discord.ext import commands

from ..games import gate, liar, roulette, wheel_image
from ..wallet import InsufficientFunds
from .casino import LOSE, PLAYING, WIN, Bet, image_file, pause
from .party import BetModal, Round, Ticket, host_round, listing, whisper

Style = discord.ButtonStyle


class NumberModal(discord.ui.Modal, title="押單一號碼（1 賠 35）"):
    number = discord.ui.TextInput(label="號碼", placeholder="0 到 36", max_length=2)
    amount = discord.ui.TextInput(label="賭注", placeholder="輸入整數金額", max_length=9)

    def __init__(self, game: "RouletteRound"):
        super().__init__()
        self.game = game

    async def on_submit(self, interaction: discord.Interaction):
        text = self.number.value.strip()
        if not text.isdecimal() or int(text) > 36:
            await whisper(interaction, "號碼必須是 0 到 36。")
            return
        modal = BetModal(self.game, int(text), "")
        modal.amount._value = self.amount.value
        await modal.on_submit(interaction)


class RouletteRound(Round):
    title = "🎯 輪盤"
    LOBBY_SECONDS = 30.0

    def __init__(self, wallet, interaction):
        super().__init__(wallet, interaction)
        self.rolling = False
        self.number: int | None = None
        for i, pick in enumerate(roulette.OUTSIDE):
            style = {"紅": Style.danger, "1–12": Style.primary, "13–24": Style.primary, "25–36": Style.primary}
            button = discord.ui.Button(label=pick, style=style.get(pick, Style.secondary), row=i // 3)
            button.callback = self.make_callback(pick)
            self.add_item(button)
        number = discord.ui.Button(label="單一號碼", style=Style.success, row=3)
        number.callback = self.press_number
        start = discord.ui.Button(label="立即轉動", emoji="🎯", row=3)
        start.callback = self.press_start
        self.add_item(number)
        self.add_item(start)

    def make_callback(self, pick: str):
        async def callback(interaction: discord.Interaction):
            await interaction.response.send_modal(BetModal(self, pick, f"押注 {pick}"))

        return callback

    async def press_number(self, interaction: discord.Interaction):
        await interaction.response.send_modal(NumberModal(self))

    def embed(self):
        def line(t: Ticket) -> str:
            text = f"<@{t.user_id}> 押 {t.pick}　{t.amount:,} 元"
            if self.number is None:
                return text
            return f"{text}：" + (f"🎉 贏得 {t.net:,} 元" if t.multiplier else "損失")

        color = PLAYING
        if self.number is not None:
            head = f"# {roulette.label(self.number)}"
            color = WIN if any(t.multiplier for t in self.tickets) else LOSE
        elif self.rolling:
            head = "停止下注，轉動中…"
        else:
            head = (
                f"<t:{self.closes_at}:R> 停止下注，可以押多項\n"
                "單一號碼 1 賠 35｜三分之一區 1 賠 2｜其他 1 賠 1"
            )
        body = listing([line(t) for t in self.tickets]) or "還沒有人下注"
        embed = discord.Embed(title=self.title, description=f"{head}\n\n{body}", color=color)
        if self.rolling:
            embed.set_image(url=f"attachment://wheel.{'gif' if self.number is None else 'png'}")
        return embed

    async def play(self):
        if not self.tickets:
            await self.cancel("沒有人下注，這局取消。")
            return
        number = roulette.spin()
        for ticket in self.tickets:
            self.settle(ticket, roulette.multiplier(ticket.pick, number))
        gif, still = await asyncio.to_thread(wheel_image.spin_roulette, number)
        self.rolling = True
        await self.redraw(image_file(gif, "wheel.gif"))
        await pause(wheel_image.SPIN_SECONDS + 1)
        self.number = number
        await self.redraw(image_file(still, "wheel.png"))


class BidModal(discord.ui.Modal, title="喊骰"):
    count = discord.ui.TextInput(label="數量（所有人的骰子合計至少幾顆）", max_length=2)
    face = discord.ui.TextInput(label="點數（2 到 6，1 點可當任意點數）", max_length=1)

    def __init__(self, game: "LiarRound"):
        super().__init__()
        self.game = game

    async def on_submit(self, interaction: discord.Interaction):
        state = self.game.state
        if interaction.user.id != state.turn or self.game.revealing:
            await whisper(interaction, "現在不是你的回合。")
        elif not (self.count.value.isdecimal() and self.face.value.isdecimal()):
            await whisper(interaction, "請輸入數字。")
        elif error := state.raise_to(int(self.count.value), int(self.face.value)):
            await whisper(interaction, error)
        else:
            await self.game.acted(interaction)


class LiarRound(Round):
    title = "🎲 吹牛"
    LOBBY_SECONDS = 60.0
    TURN_SECONDS = 60.0
    MAX_PLAYERS = 8

    def __init__(self, wallet, interaction, ante: int):
        super().__init__(wallet, interaction)
        self.ante = ante
        self.state: liar.LiarGame | None = None
        self.revealing = ""
        self.challenged = False
        self.turn_ends = 0
        join = discord.ui.Button(label="加入", style=Style.primary, emoji="🎫")
        join.callback = self.press_join
        start = discord.ui.Button(label="開始", emoji="🎲")
        start.callback = self.press_start
        self.add_item(join)
        self.add_item(start)

    def join(self, user_id, bet, pick=0):
        if any(t.user_id == user_id for t in self.tickets):
            return "你已經加入了。"
        if len(self.tickets) >= self.MAX_PLAYERS:
            return "人數已滿。"
        return super().join(user_id, bet, pick)

    async def press_join(self, interaction: discord.Interaction):
        await whisper(interaction, self.join(interaction.user.id, self.ante))

    async def press_look(self, interaction: discord.Interaction):
        hand = self.state.hands.get(interaction.user.id)
        await whisper(interaction, f"你的骰子：\n# {' '.join(map(str, hand))}" if hand else "你不在場上。")

    async def press_bid(self, interaction: discord.Interaction):
        if interaction.user.id != self.state.turn or self.revealing:
            await whisper(interaction, "現在不是你的回合。")
        else:
            await interaction.response.send_modal(BidModal(self))

    async def press_challenge(self, interaction: discord.Interaction):
        if interaction.user.id != self.state.turn or self.revealing:
            await whisper(interaction, "現在不是你的回合。")
        elif self.state.bid is None:
            await whisper(interaction, "還沒有人喊，不能抓。")
        else:
            self.challenged = True
            await self.acted(interaction)

    async def acted(self, interaction: discord.Interaction) -> None:
        self.changed.set()
        await interaction.response.defer()
        # 一局可能超過 15 分鐘，改用最新操作的權杖更新訊息
        self.origin = interaction

    def embed(self):
        if self.state is None:
            people = "\n".join(f"<@{t.user_id}>" for t in self.tickets)
            text = (
                f"每人投入 **{self.ante:,}** 元作為獎池\n"
                f"<t:{self.closes_at}:R> 開始，需要 2 到 {self.MAX_PLAYERS} 人\n\n{people}"
            )
            return discord.Embed(title=self.title, description=text, color=PLAYING)
        pot = self.ante * len(self.tickets)
        rows = [
            f"<@{p}> " + ("🎲" * n if n else "淘汰") + (" ◀" if p == self.state.turn and not self.state.winner else "")
            for p, n in self.state.dice.items()
        ]
        if self.state.winner:
            head = f"{self.revealing}\n\n🏆 <@{self.state.winner}> 獲勝，贏得獎池 **{pot:,}** 元！"
        elif self.revealing:
            head = self.revealing
        else:
            bid = self.state.bid
            now = f"<@{self.state.bidder}> 喊了 **{bid[0]} 個 {bid[1]}**" if bid else "新的一輪，請先喊骰"
            head = f"{now}\n輪到 <@{self.state.turn}>，<t:{self.turn_ends}:R> 逾時算輸這一輪"
        color = WIN if self.state.winner else PLAYING
        body = "\n".join(rows)
        return discord.Embed(
            title=self.title, description=f"獎池 **{pot:,}** 元｜場上共 {self.state.total} 顆骰子\n\n{head}\n\n{body}", color=color
        )

    async def play(self):
        if len(self.tickets) < 2:
            await self.cancel("人數不足，已退還賭注。")
            return
        self.state = state = liar.LiarGame([t.user_id for t in self.tickets])
        for label, style, emoji, callback in (
            ("看骰子", Style.secondary, "👀", self.press_look),
            ("喊", Style.primary, "📣", self.press_bid),
            ("抓", Style.danger, "✋", self.press_challenge),
        ):
            button = discord.ui.Button(label=label, style=style, emoji=emoji)
            button.callback = callback
            self.add_item(button)
        while state.winner is None:
            self.challenged = False
            turn, before = state.turn, state.bid
            self.turn_ends = int(time.time() + self.TURN_SECONDS)
            self.changed.clear()
            await self.redraw()
            # 更新畫面的期間玩家可能已經行動，先檢查再等待
            if state.bid == before and not self.challenged:
                await self.wait_change(self.TURN_SECONDS)
            if state.bid != before and not self.challenged:
                continue
            if self.challenged:
                loser = state.challenge()
                hands = "\n".join(f"<@{p}>：{' '.join(map(str, hand))}" for p, hand in state.hands.items())
                self.revealing = (
                    f"<@{turn}> 抓 <@{state.bidder}> 的 **{state.bid[0]} 個 {state.bid[1]}**\n{hands}\n"
                    f"實際有 **{state.actual()}** 個，<@{loser}> 輸了，失去一顆骰子"
                )
            else:
                loser = turn
                self.revealing = f"⏰ <@{loser}> 逾時，失去一顆骰子"
            await self.redraw()
            await pause(5)
            state.lose_die(loser)
            if state.winner is None:
                self.revealing = ""
        for ticket in self.tickets:
            self.settle(ticket, 100 * len(self.tickets) if ticket.user_id == state.winner else 0)
        for item in self.children:
            item.disabled = True
        await self.redraw()


class ShotModal(discord.ui.Modal, title="射龍門"):
    amount = discord.ui.TextInput(label="賭注", placeholder="不能超過彩池", max_length=12)

    def __init__(self, game: "GateRound", turn: int, direction: str):
        super().__init__()
        self.game, self.turn, self.direction = game, turn, direction

    async def on_submit(self, interaction: discord.Interaction):
        text = self.amount.value.replace(",", "").strip()
        bet = int(text) if text.isdecimal() else 0
        error = self.game.shoot(interaction.user.id, self.turn, bet, self.direction)
        if error:
            await whisper(interaction, error)
        else:
            await self.game.acted(interaction)


class GateRound(LiarRound):
    """彩池制。輸贏都先記帳，整局結束才一起結算，中途出錯就能全部還原。"""

    title = "🐉 射龍門"
    TURN_SECONDS = 45.0
    CYCLES = 3

    def __init__(self, wallet, interaction, ante: int):
        super().__init__(wallet, interaction, ante)
        self.players: list[int] = []
        self.pot = 0
        self.won: dict[int, int] = {}
        self.turn = -1  # 第幾手，用來擋掉上一手留下的輸入視窗
        self.gate: gate.Gate | None = None
        self.shot: tuple[int, str] | None = None
        self.passed = False
        self.message = ""
        self.ended = False

    @property
    def shooter(self) -> int:
        return self.players[self.turn % len(self.players)]

    def shoot(self, user: int, turn: int, bet: int, direction: str) -> str | None:
        """下注射門，不合法時回傳原因。沒有 await，不會重複射。"""
        if user != self.shooter or turn != self.turn or self.shot or self.passed or self.message:
            return "現在不是你的回合。"
        if not 1 <= bet <= self.pot:
            return f"賭注必須是 1 到 {self.pot:,}（目前彩池）。"
        reserve = bet * self.gate.worst
        try:
            hold = self.wallet.place_bet(self.guild_id, user, reserve, self.title)
        except InsufficientFunds as error:
            return f"撞柱要賠 {self.gate.worst} 倍，所以需要有 {reserve:,} 元。{error}"
        self.wallet.settle(hold, reserve)
        outcome = self.gate.result(direction)
        if outcome > 0:
            self.won[user] += bet
            self.pot -= bet
        else:
            lost = -outcome * bet
            self.tickets.append(Ticket(user, lost, self.wallet.place_bet(self.guild_id, user, lost, self.title, self.channel_id)))
            self.pot += lost
        self.shot = (bet, direction)
        return None

    async def press_shoot(self, interaction: discord.Interaction, direction: str):
        if interaction.user.id != self.shooter or self.shot or self.passed or self.message:
            await whisper(interaction, "現在不是你的回合。")
        else:
            await interaction.response.send_modal(ShotModal(self, self.turn, direction))

    async def press_pass(self, interaction: discord.Interaction):
        if interaction.user.id != self.shooter or self.shot or self.passed or self.message:
            await whisper(interaction, "現在不是你的回合。")
            return
        self.passed = True
        await self.acted(interaction)

    def buttons(self) -> None:
        self.clear_items()
        shots = (("往上射", "上"), ("往下射", "下")) if self.gate.pair else (("射門", ""),)
        for label, direction in shots:
            button = discord.ui.Button(label=label, style=Style.danger, emoji="🏹")

            async def callback(interaction, direction=direction):
                await self.press_shoot(interaction, direction)

            button.callback = callback
            self.add_item(button)
        skip = discord.ui.Button(label="跳過", style=Style.secondary)
        skip.callback = self.press_pass
        self.add_item(skip)

    def embed(self):
        if not self.players:
            return super().embed()

        def show(card) -> str:
            return f"**{card[1]}{card[0]}**"

        middle = show(self.gate.shot) if self.shot and self.message else "❔"
        head = f"# {show(self.gate.low)}　{middle}　{show(self.gate.high)}"
        if self.ended:
            head += f"\n{self.message}"
        elif self.message:
            head += f"\n{self.message}"
        else:
            hint = "兩柱相同，猜第三張比較大或小，撞柱賠 3 倍" if self.gate.pair else "第三張在中間就贏，撞柱賠 2 倍"
            head += f"\n輪到 <@{self.shooter}>，{hint}\n<t:{self.turn_ends}:R> 逾時自動跳過"
        rows = []
        for p in self.players:
            net = self.won[p] - sum(t.amount for t in self.tickets if t.user_id == p)
            rows.append(f"<@{p}>　{net:+,} 元" + (" ◀" if p == self.shooter and not self.ended else ""))
        turns = f"第 {self.turn // len(self.players) + 1} / {self.CYCLES} 輪"
        return discord.Embed(
            title=self.title, description=f"彩池 **{self.pot:,}** 元｜{turns}\n{head}\n\n" + "\n".join(rows),
            color=WIN if self.ended else PLAYING,
        )

    async def play(self):
        if len(self.tickets) < 2:
            await self.cancel("人數不足，已退還賭注。")
            return
        self.players = [t.user_id for t in self.tickets]
        self.won = dict.fromkeys(self.players, 0)
        self.pot = self.ante * len(self.players)
        for _ in range(self.CYCLES * len(self.players)):
            self.turn += 1
            self.gate, self.shot, self.passed, self.message = gate.deal(), None, False, ""
            self.buttons()
            self.turn_ends = int(time.time() + self.TURN_SECONDS)
            self.changed.clear()
            await self.redraw()
            if not self.shot and not self.passed:
                await self.wait_change(self.TURN_SECONDS)
            if self.shot:
                bet, direction = self.shot
                outcome = self.gate.result(direction)
                text = {1: "🎉 射中了！贏得", -1: "沒射中，賠"}.get(outcome, "💥 撞柱！賠")
                self.message = f"<@{self.shooter}> {text} **{bet * abs(outcome):,}** 元"
            else:
                self.message = f"<@{self.shooter}> 跳過"
            await self.redraw()
            await pause(3 if self.shot else 1.5)
            if self.pot == 0:
                break
        # 剩餘彩池平分，除不盡的部分給前面的人
        share, extra = divmod(self.pot, len(self.players))
        for i, player in enumerate(self.players):
            self.won[player] += share + (i < extra)
        paid = set()
        for ticket in self.tickets:
            first = ticket.user_id not in paid
            paid.add(ticket.user_id)
            self.wallet.settle(ticket.bet_id, self.won[ticket.user_id] if first else 0)
            ticket.multiplier = 0
        self.message = "彩池被射光了，遊戲結束！" if self.pot == 0 else f"遊戲結束，剩餘彩池 {self.pot:,} 元由所有人平分"
        self.ended = True
        for item in self.children:
            item.disabled = True
        await self.redraw()


@app_commands.guild_only()
class Tables(commands.Cog):
    def __init__(self, bot):
        self.wallet = bot.wallet
        self.roulettes: dict[int, RouletteRound] = {}
        self.liars: dict[int, LiarRound] = {}
        self.gates: dict[int, GateRound] = {}

    @app_commands.command(name="輪盤", description="開一局輪盤，同頻道的人都能下注")
    async def roulette(self, interaction: discord.Interaction):
        if interaction.channel_id in self.roulettes:
            await whisper(interaction, "這個頻道已經有一局輪盤，請直接在那則訊息下注。")
            return
        await host_round(self.roulettes, RouletteRound(self.wallet, interaction))

    @app_commands.command(name="吹牛", description="大話骰，2 到 8 人，最後留下的人贏得獎池")
    @app_commands.rename(bet="賭注")
    @app_commands.describe(bet="每人投入的賭注")
    async def liar(self, interaction: discord.Interaction, bet: Bet):
        await self.pot_game(interaction, self.liars, LiarRound, bet)

    @app_commands.command(name="射龍門", description="2 到 8 人輪流射門，贏的拿彩池，輸的賠進彩池")
    @app_commands.rename(bet="底注")
    @app_commands.describe(bet="每人先投入彩池的金額")
    async def dragon_gate(self, interaction: discord.Interaction, bet: Bet):
        await self.pot_game(interaction, self.gates, GateRound, bet)

    async def pot_game(self, interaction: discord.Interaction, rounds: dict, kind: type[LiarRound], bet: int) -> None:
        if interaction.channel_id in rounds:
            await whisper(interaction, f"這個頻道已經有一局{kind.title}，可以在那則訊息按「加入」。")
            return
        game = kind(self.wallet, interaction, bet)
        message = game.join(interaction.user.id, bet)
        if not game.tickets:
            await whisper(interaction, message)
            return
        await host_round(rounds, game)


async def setup(bot):
    await bot.add_cog(Tables(bot))
