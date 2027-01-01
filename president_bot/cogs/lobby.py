"""聊天大廳：隨機出現的寵物拍賣與卡牌，以及寵物的提醒與死亡公告。"""

import asyncio
import logging
import time

import discord
from discord.ext import commands, tasks

from ..cards import Card, Cards
from ..catalog import catalog
from ..games.casino import rng
from ..pets import Auction, Pet, Pets, pick_species, wan
from ..stores import Settings
from ..wallet import UserError
from ..weather import LIVE, REFRESH_SECONDS, WeatherError
from .boards import TextModal, whisper
from .casino import LOSE, WIN

log = logging.getLogger(__name__)
SETTING = "lobby_channel"
# 名稱: 兩次出現之間的秒數
INTERVALS = {"寵物": (2 * 3_600, 5 * 3_600), "卡牌": (20 * 60, 60 * 60)}
CHAT_SECONDS = 600  # 最近這段時間有人聊天才會出現
CARE_SECONDS = 300  # 每隔多久檢查寵物
CARD_SECONDS = 180  # 卡牌多久沒人撿會消失


class LobbyError(UserError):
    pass


def picture(embed: discord.Embed, image, name: str) -> list[discord.File]:
    """把圖片放進 embed，回傳要一起送出的檔案。"""
    if not image:
        return []
    embed.set_image(url=f"attachment://{name}{image.suffix.lower()}")
    return [discord.File(image, f"{name}{image.suffix.lower()}")]


class AuctionView(discord.ui.View):
    """出價只改變狀態，由 run() 統一更新訊息。"""

    REFRESH_SECONDS = 1.5

    def __init__(self, auction: Auction):
        super().__init__(timeout=None)
        self.auction = auction
        self.changed = asyncio.Event()
        self.message: discord.Message | None = None
        self.offer = 0
        self.label()

    def label(self) -> None:
        """按鈕上的金額就是實際出價，不會因為別人剛出價而付得更多。"""
        self.offer = self.auction.minimum
        self.quick.label = f"出價 {wan(self.offer)}"

    def embed(self) -> discord.Embed:
        a, s = self.auction, self.auction.species
        stage = s.stages[0]
        now = f"目前最高 **{wan(a.price)}**　<@{a.leader}>" if a.leader else f"起標價 **{wan(a.minimum)}**"
        needs = [s.note] if s.note else []
        if s.temp:
            needs.append(f"適合溫度 {s.temp[0]:g} 到 {s.temp[1]:g}°C")
        if s.humid:
            needs.append(f"適合濕度 {s.humid[0]:g} 到 {s.humid[1]:g}%")
        if s.foods:
            needs.append(f"吃{'、'.join(s.foods)}")
        text = (
            f"{now}\n領養價 {wan(s.price)}\n<t:{a.until}:R> 結標\n\n" + "\n".join(f"・{x}" for x in needs)
            + ("\n\n" + "\n".join(f"<@{user}> 出價 {wan(n)}" for user, n in reversed(a.history)) if a.history else "")
        )
        embed = discord.Embed(title=f"🔨 野生的{stage.emoji} {s.name}出現了！", description=text, color=0xF1C40F)
        embed.set_footer(text=f"被超過會立刻退款。最後 {a.EXTEND} 秒內有人出價會延長")
        picture(embed, stage.image, "pet")
        return embed

    async def bid(self, interaction: discord.Interaction, amount: int) -> None:
        try:
            self.auction.bid(interaction.user.id, amount, time.time())
        except UserError as error:
            await whisper(interaction, str(error))
            return
        self.changed.set()
        await whisper(interaction, f"出價 {wan(amount)} 成功，被超過時會退款。")

    @discord.ui.button(label="出價", emoji="💰", style=discord.ButtonStyle.success)
    async def quick(self, interaction: discord.Interaction, _):
        await self.bid(interaction, self.offer)

    @discord.ui.button(label="自訂金額", emoji="✏️", style=discord.ButtonStyle.secondary)
    async def custom(self, interaction: discord.Interaction, _):
        async def send(answer: discord.Interaction, text: str):
            text = text.replace(",", "").strip()
            if text.isdecimal():
                await self.bid(answer, int(text))
            else:
                await whisper(answer, "請輸入整數金額，例如 35000。")

        await interaction.response.send_modal(TextModal("出價", "金額（元）", f"至少 {self.auction.minimum}", send))

    async def edit(self, **changes) -> None:
        try:
            await self.message.edit(**changes)
        except discord.HTTPException:
            log.warning("無法更新拍賣訊息")

    async def run(self) -> None:
        a = self.auction
        try:
            while (left := a.until - time.time()) > 0:
                try:
                    await asyncio.wait_for(self.changed.wait(), left)
                except TimeoutError:
                    continue
                self.changed.clear()
                self.label()
                await self.edit(embed=self.embed(), view=self)
                await asyncio.sleep(self.REFRESH_SECONDS)
            winner = a.finish(int(time.time()))
        finally:
            self.stop()
            a.refund()  # 正常成交後沒有東西可退
        stage = a.species.stages[0]
        if winner is None:
            embed = discord.Embed(title=f"💨 {stage.emoji} {a.species.name}離開了", description="沒有人出價。", color=LOSE)
        else:
            text = f"<@{winner}> 以 **{wan(a.price)}** 得標！\n用 `/寵物 查看` 照顧牠，記得先看清楚牠的需求。"
            embed = discord.Embed(title=f"🎉 {stage.emoji} {a.species.name}有新家了", description=text, color=WIN)
        picture(embed, stage.image, "pet")
        await self.edit(embed=embed, view=None)


class CardDrop(discord.ui.View):
    """先按先贏。"""

    def __init__(self, cards: Cards, guild: int, card: Card):
        super().__init__(timeout=CARD_SECONDS)
        self.cards, self.guild, self.card = cards, guild, card
        self.winner: int | None = None
        self.message: discord.Message | None = None

    def embed(self, text: str) -> discord.Embed:
        c = self.card
        embed = discord.Embed(
            title=f"🎴 {c.rarity.emoji} {c.rarity.name}　{c.emoji} {c.name}", description=text, color=int(c.rarity.color[1:], 16)
        )
        picture(embed, c.image, "card")
        return embed

    @discord.ui.button(label="撿起來", emoji="✋", style=discord.ButtonStyle.success)
    async def claim(self, interaction: discord.Interaction, _):
        if self.winner is not None:
            await whisper(interaction, "慢了一步，已經被撿走了。")
            return
        self.winner = interaction.user.id
        new = self.cards.give(self.guild, self.winner, self.card)
        self.stop()
        await interaction.response.edit_message(embed=self.embed(f"<@{self.winner}> 撿到了！{'🆕 第一次擁有' if new else ''}"), view=None)

    async def on_timeout(self) -> None:
        try:
            await self.message.edit(embed=self.embed("沒有人撿，被風吹走了。"), view=None)
        except discord.HTTPException:
            log.warning("無法更新卡牌掉落訊息")


class LobbyCog(commands.Cog):
    def __init__(self, bot):
        self.bot = bot
        self.pets, self.cards, self.settings = Pets(bot.wallet, catalog()), Cards(bot.wallet, catalog()), Settings(bot.wallet)
        self.auctions: dict[int, asyncio.Task | None] = {}  # None 代表正在發送訊息
        self.next: dict[tuple[int, str], float] = {}
        self.chatted: dict[int, float] = {}

    async def cog_load(self):
        if gap := self.pets.resume(int(time.time())):
            log.info("機器人停止了 %d 分鐘，寵物的時間也跟著暫停", gap // 60)
        LIVE.attach(self.pets.db)
        self.forecast.start()
        self.tick.start()
        self.care.start()

    async def cog_unload(self):
        self.forecast.cancel()
        self.tick.cancel()
        self.care.cancel()
        for task in self.auctions.values():
            if task:
                task.cancel()

    @commands.Cog.listener()
    async def on_message(self, message: discord.Message):
        if message.guild and not message.author.bot:
            self.chatted[message.channel.id] = time.time()

    def channel(self, guild: int):
        return self.bot.get_channel(int(self.settings.get(guild, SETTING) or 0))

    def forget(self, guild: int) -> None:
        """重新計算下一次出現的時間。"""
        for kind in INTERVALS:
            self.next.pop((guild, kind), None)

    # ---------- 隨機出現 ----------
    @tasks.loop(seconds=30)
    async def tick(self):
        try:
            await self.step(time.time())
        except Exception:
            log.exception("大廳活動發生錯誤")

    @tick.before_loop
    async def wait_ready(self):
        await self.bot.wait_until_ready()

    async def step(self, now: float) -> None:
        for guild in self.bot.guilds:
            channel = self.channel(guild.id)
            if channel is None:
                continue
            for kind, action in (("寵物", self.start_auction), ("卡牌", self.drop_card)):
                due = self.next.setdefault((guild.id, kind), now + rng.uniform(*INTERVALS[kind]))
                if now < due or now - self.chatted.get(channel.id, 0) > CHAT_SECONDS:
                    continue
                self.next[guild.id, kind] = now + rng.uniform(*INTERVALS[kind])
                try:
                    await action(guild.id, channel)
                except LobbyError as error:
                    log.warning("%s無法出現：%s", kind, error)

    async def start_auction(self, guild: int, channel) -> None:
        if guild in self.auctions:
            raise LobbyError("已經有一場拍賣在進行了。")
        species = pick_species(self.pets.catalog)
        if species is None:
            raise LobbyError("pets.toml 沒有可以拍賣的寵物，請檢查 weight。")
        self.auctions[guild] = None
        view = AuctionView(Auction(self.pets, guild, species, int(time.time())))
        embed = view.embed()
        try:
            view.message = await channel.send(embed=embed, files=picture(embed, species.stages[0].image, "pet"), view=view)
        except discord.HTTPException as error:
            del self.auctions[guild]
            raise LobbyError("機器人無法在這個頻道發送訊息或圖片。") from error
        self.auctions[guild] = asyncio.create_task(self.sell(guild, view))

    async def sell(self, guild: int, view: AuctionView) -> None:
        try:
            await view.run()
        except Exception:
            log.exception("拍賣時發生錯誤")
        finally:
            self.auctions.pop(guild, None)

    async def drop_card(self, guild: int, channel) -> None:
        view = CardDrop(self.cards, guild, self.cards.pick())
        embed = view.embed(f"地上有一張卡牌！先撿先贏，<t:{int(time.time()) + CARD_SECONDS}:R> 消失")
        try:
            view.message = await channel.send(embed=embed, files=picture(embed, view.card.image, "card"), view=view)
        except discord.HTTPException as error:
            raise LobbyError("機器人無法在這個頻道發送訊息或圖片。") from error

    # ---------- 天氣 ----------
    @tasks.loop(seconds=CARE_SECONDS)
    async def forecast(self):
        try:
            await self.update_weather(time.time())
        except Exception:
            log.exception("更新天氣時發生錯誤")

    @forecast.before_loop
    async def wait_ready_first(self):
        await self.bot.wait_until_ready()

    async def update_weather(self, now: float) -> None:
        """每半小時更新一次，失敗時 5 分鐘後再試。"""
        if now - LIVE.updated < REFRESH_SECONDS:
            return
        try:
            await LIVE.refresh(self.pets.catalog, now)
        except WeatherError as error:
            log.warning("無法取得即時天氣，先用已有的預報或模擬天氣：%s", error)

    # ---------- 寵物的提醒與死亡 ----------
    @tasks.loop(seconds=CARE_SECONDS)
    async def care(self):
        try:
            await self.check_pets(int(time.time()))
        except Exception:
            log.exception("檢查寵物時發生錯誤")

    @care.before_loop
    async def wait_ready_too(self):
        await self.bot.wait_until_ready()

    async def check_pets(self, now: int) -> None:
        self.pets.infect(now, CARE_SECONDS)
        dead, worried = self.pets.reap(now)
        for pet in dead:
            text = f"🪦 <@{pet.user}> 的{pet.stage.emoji} **{discord.utils.escape_markdown(pet.name)}**（{pet.species.name} Lv.{pet.level}）{pet.cause}。已經安置在 `/寵物 靈骨塔`。"
            await self.tell(pet.guild, pet.user, text, public=True)
        for pet in worried:
            text = f"🚨 {pet.stage.emoji} **{discord.utils.escape_markdown(pet.name)}**有危險：{'；'.join(pet.worries())}。請用 `/寵物 查看` 照顧牠。"
            await self.tell(pet.guild, pet.user, text, public=False)
        for guild, user, text in self.pets.collect_rent(now):
            await self.tell(guild, user, text, public=False)

    async def tell(self, guild: int, user_id: int, text: str, public: bool) -> None:
        """私訊飼主；public 或私訊失敗時在大廳發布。"""
        try:
            user = self.bot.get_user(user_id) or await self.bot.fetch_user(user_id)
            await user.send(text)
        except discord.HTTPException:
            text, public = text if public else f"<@{user_id}> {text}", True
        channel = self.channel(guild) if public else None
        if channel:
            try:
                await channel.send(text, allowed_mentions=discord.AllowedMentions(users=[discord.Object(user_id)]))
            except discord.HTTPException:
                log.warning("無法在大廳發布寵物訊息")


async def setup(bot):
    await bot.add_cog(LobbyCog(bot))
