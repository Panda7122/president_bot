import asyncio
import logging

import discord
from discord import app_commands
from discord.ext import commands

from .. import media
from ..audio import SeekableAudio
from ..music_queue import Bid, MusicQueue, Track
from ..wallet import InsufficientFunds

log = logging.getLogger(__name__)
MAX_QUEUE = 100
MAX_BID = 1_000_000
IDLE_SECONDS = 180
GAME = "🎵 優先播放"


def clock(seconds: int) -> str:
    return f"{seconds // 60}:{seconds % 60:02d}"


def name(track: Track) -> str:
    title = discord.utils.escape_markdown(track.title[:80]).replace("[", "［").replace("]", "］")
    return f"[{title}]({track.url})（{clock(track.duration)}）"


SEEK_SECONDS = 10
VOLUME_STEP, MAX_VOLUME = 10, 200
REFRESH_SECONDS = 10
BAR = 18


class ControlPanel(discord.ui.View):
    """正在播放的控制面板。同一個語音頻道的人都能操作。"""

    def __init__(self, player: "Player"):
        super().__init__(timeout=None)
        self.player = player
        rows = (
            (("⏪", "10 秒", self.back), ("⏯️", None, self.toggle), ("⏩", "10 秒", self.forward), ("⏭️", "跳過", self.skip)),
            (("🔉", None, self.quieter), ("🔊", None, self.louder), ("🔀", "隨機", self.shuffle), ("📜", "佇列", self.queue)),
        )
        for row, buttons in enumerate(rows):
            for emoji, label, callback in buttons:
                button = discord.ui.Button(emoji=emoji, label=label, row=row)
                button.callback = callback
                self.add_item(button)

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        player, voice = self.player, interaction.user.voice
        if player.panel is not self or player.source is None:
            text = "這個面板已經失效，請用 `/播放器` 叫出新的。"
        elif voice is None or voice.channel != player.voice.channel:
            text = "你必須和機器人在同一個語音頻道。"
        else:
            return True
        await interaction.response.send_message(text, ephemeral=True)
        return False

    async def show(self, interaction: discord.Interaction, note: str) -> None:
        self.player.note = f"{note}（{interaction.user.mention}）"
        await interaction.response.edit_message(embed=self.player.embed(), view=self)

    async def seek(self, interaction: discord.Interaction, seconds: int) -> None:
        player = self.player
        if player.current.total and not player.may_control(interaction.user):
            await interaction.response.send_message("這是付費歌曲，只有點歌者與管理員可以快轉或倒退。", ephemeral=True)
            return
        position = await asyncio.to_thread(player.source.seek, seconds)
        await self.show(interaction, f"{'⏩ 快轉' if seconds > 0 else '⏪ 倒退'}到 {clock(int(position))}")

    async def back(self, interaction: discord.Interaction):
        await self.seek(interaction, -SEEK_SECONDS)

    async def forward(self, interaction: discord.Interaction):
        await self.seek(interaction, SEEK_SECONDS)

    async def toggle(self, interaction: discord.Interaction):
        await self.show(interaction, self.player.toggle())

    async def volume(self, interaction: discord.Interaction, change: int) -> None:
        self.player.set_volume(self.player.volume + change)
        await self.show(interaction, f"🔊 音量 {self.player.volume}%")

    async def quieter(self, interaction: discord.Interaction):
        await self.volume(interaction, -VOLUME_STEP)

    async def louder(self, interaction: discord.Interaction):
        await self.volume(interaction, VOLUME_STEP)

    async def shuffle(self, interaction: discord.Interaction):
        n = self.player.queue.shuffle()
        await self.show(interaction, f"🔀 已隨機排列 {n} 首免費歌曲" if n else "🔀 沒有免費歌曲可以排列")

    async def skip(self, interaction: discord.Interaction):
        await self.show(interaction, self.player.request_skip(interaction.user))

    async def queue(self, interaction: discord.Interaction):
        await interaction.response.send_message(embed=self.player.queue_embed(), ephemeral=True)


class Player:
    """一個伺服器的播放器。付費在播放結束前都保留為未結算，播放失敗即可退款。"""

    def __init__(self, cog: "Music", voice: discord.VoiceClient, channel):
        self.cog = cog
        self.wallet = cog.wallet
        self.voice = voice
        self.channel = channel
        self.queue = MusicQueue()
        self.current: Track | None = None
        self.skip_votes: set[int] = set()
        self.skipped = False
        self.added = asyncio.Event()
        self.task: asyncio.Task | None = None
        self.source: SeekableAudio | None = None
        self.output: discord.PCMVolumeTransformer | None = None
        self.volume = 100
        self.panel: ControlPanel | None = None
        self.message: discord.Message | None = None
        self.note = ""

    def close_bids(self, track: Track, refund: bool) -> None:
        for bid in track.bids:
            self.wallet.settle(bid.bet_id, bid.amount if refund else 0)
        if refund:
            track.bids.clear()

    def listeners(self) -> list[discord.Member]:
        return [m for m in self.voice.channel.members if not m.bot]

    async def say(self, text: str) -> discord.Message | None:
        try:
            return await self.channel.send(text, suppress_embeds=True)
        except discord.HTTPException:
            log.warning("無法在文字頻道發送播放訊息")
            return None

    # ---------- 控制 ----------
    def may_control(self, user: discord.Member) -> bool:
        return user.id == self.current.requester_id or user.guild_permissions.manage_channels

    def toggle(self) -> str:
        if self.voice.is_paused():
            self.voice.resume()
            return "▶️ 繼續播放"
        self.voice.pause()
        return "⏸️ 已暫停"

    def set_volume(self, percent: int) -> None:
        self.volume = max(0, min(MAX_VOLUME, percent))
        if self.output:
            self.output.volume = self.volume / 100

    def request_skip(self, user: discord.Member) -> str:
        """點歌者與管理員直接跳過，其他人計入投票。"""
        if not self.may_control(user):
            self.skip_votes.add(user.id)
            present = {m.id for m in self.listeners()}
            votes, needed = len(self.skip_votes & present), len(present) // 2 + 1
            if votes < needed:
                return f"🗳️ 跳過投票 {votes}/{needed}"
        self.skipped = True
        self.voice.stop()
        return f"⏭️ 已跳過 {name(self.current)}"

    # ---------- 畫面 ----------
    def embed(self) -> discord.Embed:
        track, position = self.current, self.source.position
        at = min(BAR - 1, int(position / max(track.duration, 1) * BAR))
        state = "⏸️ 已暫停" if self.voice.is_paused() else "🎶 正在播放"
        text = (
            f"{name(track)}\n由 <@{track.requester_id}> 點播"
            + (f"，累計出價 {track.total:,} 元" if track.total else "")
            + f"\n\n{'▬' * at}🔘{'▬' * (BAR - 1 - at)}\n{clock(int(position))} / {clock(track.duration)}｜🔊 {self.volume}%"
            + f"｜等待中 {len(self.queue.waiting)} 首"
            + (f"\n\n{self.note}" if self.note else "")
        )
        return discord.Embed(title=state, description=text, color=0x3498DB)

    def queue_embed(self) -> discord.Embed:
        order = self.queue.order()
        lines = [
            f"{i}. {name(t)}｜" + (f"💰 {t.total:,} 元" if t.total else "免費")
            for i, t in enumerate(order[:10], 1)
        ]
        if len(order) > 10:
            lines.append(f"…還有 {len(order) - 10} 首")
        now = name(self.current) if self.current else "無"
        text = f"**正在播放**\n{now}\n\n**預計播放順序**\n" + ("\n".join(lines) or "空的")
        return discord.Embed(title="🎵 播放佇列", description=text, color=0x3498DB)

    async def edit_panel(self, **changes) -> None:
        if self.message:
            try:
                await self.message.edit(**changes)
            except discord.HTTPException:
                log.warning("無法更新播放面板")

    async def play(self, track: Track) -> bool:
        """播放一首歌直到結束，成功播出回傳 True。"""
        loop, done = asyncio.get_running_loop(), asyncio.Event()
        errors: list[Exception] = []

        def after(error):
            if error:
                errors.append(error)
            loop.call_soon_threadsafe(done.set)

        self.message = await self.say(f"⏳ 正在準備 {name(track)}，幾秒後開始播放")
        try:
            async with media.audio_file(track) as path:
                self.source = source = SeekableAudio(str(path), track.duration)
                self.output = discord.PCMVolumeTransformer(source, self.volume / 100)
                self.note, self.panel = "", ControlPanel(self)
                self.voice.play(self.output, after=after)
                while not done.is_set():
                    await self.edit_panel(content=None, embed=self.embed(), view=self.panel)
                    try:
                        await asyncio.wait_for(done.wait(), REFRESH_SECONDS)
                    except TimeoutError:
                        pass
        finally:
            if self.panel:
                self.panel.stop()
            self.source = self.output = self.panel = None
            ending = f"⏭️ 已跳過 {name(track)}" if self.skipped else f"✅ 已播放 {name(track)}"
            await self.edit_panel(content=ending, embed=None, view=None, suppress=True)
            self.message = None
        # ffmpeg 讀不到音訊時會立刻結束，不一定回報錯誤
        too_short = source.heard * 0.02 < min(3, track.duration / 2)
        return self.skipped or not (errors or too_short)

    async def run(self) -> None:
        try:
            while self.voice.is_connected():
                track = self.queue.pop()
                if track is None:
                    self.added.clear()
                    try:
                        await asyncio.wait_for(self.added.wait(), IDLE_SECONDS)
                    except TimeoutError:
                        await self.say("👋 太久沒有人點歌，先離開了。")
                        return
                    continue
                if not self.listeners():
                    self.close_bids(track, refund=True)
                    await self.say("👋 語音頻道沒有人，先離開了，未播放歌曲的費用已退還。")
                    return
                self.current, self.skipped = track, False
                self.skip_votes.clear()
                try:
                    played = await self.play(track)
                except (media.MediaError, discord.ClientException) as error:
                    log.warning("播放失敗：%s", error)
                    played = False
                refund = "，費用已退還" if track.total else ""
                self.close_bids(track, refund=not played)
                if not played:
                    await self.say(f"⚠️ 無法播放 {name(track)}{refund}")
                self.current = None
        except Exception:
            log.exception("播放器發生錯誤")
        finally:
            await self.shutdown()

    async def shutdown(self) -> None:
        self.cog.players.pop(self.voice.guild.id, None)
        leftovers = self.queue.waiting + ([self.current] if self.current else [])
        self.queue.waiting = []
        self.current = None
        for track in leftovers:
            self.close_bids(track, refund=True)
        await self.voice.disconnect(force=True)


@app_commands.guild_only()
class Music(commands.Cog):
    def __init__(self, bot):
        self.wallet = bot.wallet
        self.players: dict[int, Player] = {}
        self.connecting: dict[int, asyncio.Lock] = {}

    async def cog_unload(self):
        for player in list(self.players.values()):
            player.task.cancel()

    async def player_for(self, interaction: discord.Interaction) -> Player | None:
        """取得播放器並確認使用者在同一個語音頻道，否則私下說明原因。"""
        player = self.players.get(interaction.guild_id)
        voice = interaction.user.voice
        if player is None:
            text = "目前沒有播放音樂。"
        elif voice is None or voice.channel != player.voice.channel:
            text = "你必須和機器人在同一個語音頻道。"
        else:
            return player
        await interaction.response.send_message(text, ephemeral=True)
        return None

    def pay(self, interaction, amount: int) -> Bid:
        bet_id = self.wallet.place_bet(interaction.guild_id, interaction.user.id, amount, GAME)
        return Bid(interaction.user.id, amount, bet_id)

    @app_commands.command(name="點歌", description="免費點歌，也可以出價讓歌曲提前播放")
    @app_commands.rename(text="歌曲", amount="出價")
    @app_commands.describe(text="歌名，或 YouTube、SoundCloud 的歌曲或播放清單網址", amount="出價越高越先播放，不填則免費；播放清單不能出價")
    async def request(
        self,
        interaction: discord.Interaction,
        text: app_commands.Range[str, 1, 200],
        amount: app_commands.Range[int, 0, MAX_BID] = 0,
    ):
        voice = interaction.user.voice
        player = self.players.get(interaction.guild_id)
        if voice is None or voice.channel is None:
            await interaction.response.send_message("請先加入語音頻道。", ephemeral=True)
            return
        if player and player.voice.channel != voice.channel:
            await interaction.response.send_message("機器人正在另一個語音頻道播放。", ephemeral=True)
            return
        if amount and self.wallet.balance(interaction.guild_id, interaction.user.id) < amount:
            await interaction.response.send_message("餘額不足。", ephemeral=True)
            return
        await interaction.response.defer()
        title, skipped = None, 0
        try:
            url = media.playlist_url(text)
            if url and amount:
                raise media.MediaError("播放清單不能出價。請先免費加入，再用 `/加價` 為想先聽的歌加價。")
            if url:
                title, tracks, skipped = await media.playlist(url, interaction.user.id, MAX_QUEUE)
            else:
                tracks = [await media.search(text, interaction.user.id)]
        except media.MediaError as error:
            await interaction.followup.send(str(error))
            return

        async with self.connecting.setdefault(interaction.guild_id, asyncio.Lock()):
            player = self.players.get(interaction.guild_id)
            if player is None:
                try:
                    client = await voice.channel.connect(self_deaf=True, timeout=20)
                except (discord.ClientException, discord.HTTPException, TimeoutError) as error:
                    log.warning("無法加入語音頻道：%r", error)
                    await interaction.followup.send("無法加入語音頻道，請確認機器人有「連接」與「說話」權限。")
                    return
                player = Player(self, client, interaction.channel)
                self.players[interaction.guild_id] = player
                player.task = asyncio.create_task(player.run())
        # 從這裡到加入佇列之間沒有 await，扣款與排隊不會分開
        room = MAX_QUEUE - len(player.queue.waiting)
        if room <= 0:
            await interaction.followup.send("佇列已滿，請稍後再點。")
            return
        if title:
            for track in tracks[:room]:
                player.queue.add(track)
            player.added.set()
            text = f"✅ 已加入播放清單 **{discord.utils.escape_markdown(title[:100])}** 的 {min(room, len(tracks))} 首歌"
            if skipped:
                text += f"\n略過 {skipped} 首無法播放的歌曲"
            if len(tracks) > room or len(tracks) + skipped >= MAX_QUEUE:
                text += f"\n佇列最多 {MAX_QUEUE} 首，超過的部分沒有加入"
            await interaction.followup.send(text, suppress_embeds=True)
            return
        track = tracks[0]
        if amount:
            try:
                track.bids.append(self.pay(interaction, amount))
            except InsufficientFunds as error:
                await interaction.followup.send(str(error))
                return
        player.queue.add(track)
        place = player.queue.order().index(track) + 1
        player.added.set()
        paid = f"，出價 **{amount:,}** 元" if amount else ""
        await interaction.followup.send(f"✅ 已加入 {name(track)}{paid}，目前排第 {place} 首", suppress_embeds=True)

    async def find(self, interaction, player: Player, number: int) -> Track | None:
        order = player.queue.order()
        if number <= len(order):
            return order[number - 1]
        await interaction.response.send_message("佇列中沒有這個編號，請先用 `/佇列` 查看。", ephemeral=True)
        return None

    @app_commands.command(name="加價", description="為佇列中的歌曲加價，累計金額越高越先播放")
    @app_commands.rename(number="編號", amount="金額")
    @app_commands.describe(number="`/佇列` 顯示的編號")
    async def boost(
        self,
        interaction: discord.Interaction,
        number: app_commands.Range[int, 1, MAX_QUEUE],
        amount: app_commands.Range[int, 1, MAX_BID],
    ):
        player = await self.player_for(interaction)
        track = player and await self.find(interaction, player, number)
        if not track:
            return
        player.queue.raise_bid(track, self.pay(interaction, amount))
        place = player.queue.order().index(track) + 1
        await interaction.response.send_message(
            f"💸 {interaction.user.mention} 為 {name(track)} 加價 **{amount:,}** 元，"
            f"累計 **{track.total:,}** 元，目前排第 {place} 首",
            suppress_embeds=True,
        )

    @app_commands.command(name="佇列", description="查看正在播放與等待中的歌曲")
    async def show_queue(self, interaction: discord.Interaction):
        player = self.players.get(interaction.guild_id)
        if player is None:
            await interaction.response.send_message("目前沒有播放音樂。", ephemeral=True)
            return
        await interaction.response.send_message(embed=player.queue_embed())

    @app_commands.command(name="播放器", description="把控制面板移到最下面，可快轉、倒退、調音量")
    async def show_panel(self, interaction: discord.Interaction):
        player = await self.playing(interaction)
        if not player:
            return
        await player.edit_panel(content="控制面板已移到下方", embed=None, view=None)
        await interaction.response.send_message("🎛️ 已叫出控制面板", ephemeral=True)
        if player.source is None:  # 剛好播完
            return
        if player.panel:
            player.panel.stop()
        player.panel = ControlPanel(player)
        try:
            player.message = await interaction.channel.send(embed=player.embed(), view=player.panel)
        except discord.HTTPException:
            log.warning("無法發送播放面板")

    async def playing(self, interaction: discord.Interaction) -> Player | None:
        """同 player_for，並確認現在有歌曲在播放。"""
        player = await self.player_for(interaction)
        if player and player.source is None:
            await interaction.response.send_message("現在沒有歌曲在播放。", ephemeral=True)
            return None
        return player

    @app_commands.command(name="暫停", description="暫停或繼續播放")
    async def pause(self, interaction: discord.Interaction):
        player = await self.playing(interaction)
        if player:
            await interaction.response.send_message(player.toggle())

    @app_commands.command(name="跳過", description="點歌者與管理員可直接跳過，其他人需過半數同意")
    async def skip(self, interaction: discord.Interaction):
        player = await self.playing(interaction)
        if player:
            await interaction.response.send_message(player.request_skip(interaction.user), suppress_embeds=True)

    @app_commands.command(name="移除歌曲", description="移除自己點的歌，費用全數退還")
    @app_commands.rename(number="編號")
    async def remove(self, interaction: discord.Interaction, number: app_commands.Range[int, 1, MAX_QUEUE]):
        player = await self.player_for(interaction)
        track = player and await self.find(interaction, player, number)
        if not track:
            return
        if interaction.user.id != track.requester_id and not interaction.user.guild_permissions.manage_channels:
            await interaction.response.send_message("只能移除自己點的歌。", ephemeral=True)
            return
        player.queue.waiting.remove(track)
        refunded = track.total
        player.close_bids(track, refund=True)
        text = f"🗑️ 已移除 {name(track)}" + (f"，退還 **{refunded:,}** 元" if refunded else "")
        await interaction.response.send_message(text, suppress_embeds=True)

    @app_commands.command(name="離開語音", description="停止播放並離開，未播放的費用全數退還")
    async def leave(self, interaction: discord.Interaction):
        player = await self.player_for(interaction)
        if not player:
            return
        if len(player.listeners()) > 1 and not interaction.user.guild_permissions.manage_channels:
            await interaction.response.send_message("頻道還有其他人在聽，只有管理員能讓機器人離開。", ephemeral=True)
            return
        player.task.cancel()
        await interaction.response.send_message("👋 已離開語音頻道")


async def setup(bot):
    await bot.add_cog(Music(bot))
