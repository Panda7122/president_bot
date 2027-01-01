"""釣魚、打獵、工作、背包與水族箱。"""

import asyncio
import logging
import time

import discord
from discord import app_commands
from discord.ext import commands

from ..aquarium_image import draw_aquarium
from ..catalog import Area, Loot, catalog
from ..games.casino import rng
from ..outdoors import EXPANSIONS, TICKET_PERCENT, Outdoors, Tank
from ..wallet import UserError
from .boards import whisper
from .casino import LOSE, PLAYING, WIN, image_file
from .panel import Panel, Style

log = logging.getLogger(__name__)


def now() -> int:
    return int(time.time())


def label(item: Loot) -> str:
    return f"{item.emoji} {item.name}"


def loot_message(title: str, item: Loot, text: str) -> dict:
    embed = discord.Embed(title=title, description=f"{text}\n可以賣 **{item.price:,}** 元，已放進背包", color=WIN)
    files = []
    if item.image:
        files = [discord.File(item.image, f"loot{item.image.suffix.lower()}")]
        embed.set_thumbnail(url=f"attachment://{files[0].filename}")
    return {"embed": embed, "attachments": files, "view": None}


class Owned(discord.ui.View):
    """只有本人能按。"""

    def __init__(self, user: int, timeout: float | None):
        super().__init__(timeout=timeout)
        self.user = user

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.user.id == self.user:
            return True
        await whisper(interaction, "這是別人的，請自己輸入指令。")
        return False


class FishingRod(Owned):
    WAIT = (3.0, 10.0)
    REACT = 5.0

    def __init__(self, outdoors: Outdoors, interaction: discord.Interaction):
        super().__init__(interaction.user.id, None)
        self.outdoors, self.origin = outdoors, interaction
        self.biting = False
        self.pulled = asyncio.Event()
        self.final: dict | None = None

    def embed(self) -> discord.Embed:
        if self.biting:
            return discord.Embed(title="❗ 上鉤了！", description="快收竿！", color=LOSE)
        return discord.Embed(title="🎣 釣魚中", description="🌊🌊🌊🪝🌊🌊🌊\n等「上鉤了」出現再收竿…", color=PLAYING)

    def escaped(self, text: str) -> dict:
        return {"embed": discord.Embed(title="🎣 釣魚", description=text, color=LOSE), "attachments": [], "view": None}

    @discord.ui.button(label="收竿", emoji="🎣", style=Style.primary)
    async def pull(self, interaction: discord.Interaction, _):
        if self.final:
            await whisper(interaction, "已經收竿了。")
            return
        if self.biting:
            fish = self.outdoors.catch(interaction.guild_id, self.user)
            self.final = loot_message("🎣 釣到了！", fish, f"{interaction.user.mention} 釣到 **{label(fish)}**")
        else:
            self.final = self.escaped("太早收竿，魚還沒上鉤就嚇跑了。")
        self.pulled.set()
        await interaction.response.edit_message(**self.final)

    async def wait(self, seconds: float) -> bool:
        try:
            await asyncio.wait_for(self.pulled.wait(), seconds)
            return True
        except TimeoutError:
            return False

    async def run(self) -> None:
        await self.origin.response.send_message(embed=self.embed(), view=self)
        try:
            if await self.wait(rng.uniform(*self.WAIT)):
                return
            self.biting = True
            await self.origin.edit_original_response(embed=self.embed(), view=self)
            if await self.wait(self.REACT):
                return
            self.final = self.escaped("收竿太慢，魚跑掉了。")
            await self.origin.edit_original_response(**self.final)
        finally:
            self.stop()


class HuntPanel(Owned):
    AIM_SECONDS = 2.0

    def __init__(self, outdoors: Outdoors, interaction: discord.Interaction):
        super().__init__(interaction.user.id, 120)
        self.outdoors, self.origin = outdoors, interaction
        for area in outdoors.catalog.areas.values():
            button = discord.ui.Button(label=f"{area.emoji} {area.name}", style=Style.primary)
            button.callback = self.choose(area)
            self.add_item(button)

    def embed(self) -> discord.Embed:
        lines = []
        for area in self.outdoors.catalog.areas.values():
            animals = [x for x in self.outdoors.catalog.loot.values() if x.area == area.name]
            lines.append(
                f"{area.emoji} **{area.name}**　成功率 {area.success}%" + (f"，失敗醫藥費 {area.injury} 元" if area.injury else "")
                + "\n　" + "、".join(f"{label(a)} {a.price:,} 元" for a in animals)
            )
        return discord.Embed(title="🏹 要去哪裡打獵？", description="\n".join(lines), color=PLAYING)

    def choose(self, area: Area):
        async def go(interaction: discord.Interaction):
            try:
                animal, cost = self.outdoors.hunt(interaction.guild_id, self.user, area, now())
            except UserError as error:
                await whisper(interaction, str(error))
                return
            self.stop()
            aiming = discord.Embed(title=f"🏹 {area.name}", description="發現動靜，悄悄靠近中…", color=PLAYING)
            await interaction.response.edit_message(embed=aiming, view=None)
            await asyncio.sleep(self.AIM_SECONDS)
            if animal:
                result = loot_message("🏹 打獵成功！", animal, f"{interaction.user.mention} 在{area.name}獵到 **{label(animal)}**")
            else:
                text = f"{interaction.user.mention} 讓獵物跑掉了" + (f"，還受了傷，付了 **{cost:,}** 元醫藥費" if cost else "")
                result = {"embed": discord.Embed(title="🏹 打獵失敗", description=text, color=LOSE), "attachments": [], "view": None}
            await interaction.edit_original_response(**result)

        return go

    async def on_timeout(self) -> None:
        try:
            await self.origin.edit_original_response(view=None)
        except discord.HTTPException:
            log.debug("打獵面板逾時後無法更新")


class OwnPanel(Panel):
    """只有本人能操作的面板。"""

    def __init__(self, outdoors: Outdoors, interaction: discord.Interaction):
        super().__init__(outdoors.wallet, interaction)
        self.outdoors = outdoors
        self.user, self.owner = interaction.user.id, interaction.user.display_name
        self.build()

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.user.id == self.user:
            return True
        await whisper(interaction, "這是別人的，請自己輸入指令。")
        return False

    def select(self, placeholder: str, options: list[discord.SelectOption], row: int, action) -> None:
        """action 收到選擇的值，回傳結果文字。"""
        if not options:
            return
        menu = discord.ui.Select(placeholder=placeholder, options=options[:25], row=row)

        async def choose(interaction: discord.Interaction):
            await self.perform(interaction, lambda: action(menu.values[0]))

        menu.callback = choose
        self.add_item(menu)


class WorkPanel(OwnPanel):
    def embed(self) -> discord.Embed:
        times = self.outdoors.worked(self.guild, self.user)
        lines = [
            f"{'✅' if times >= j.need else '🔒'} {j.emoji} **{j.name}**　約 {j.wage:,} 元" + (f"（需工作 {j.need} 次）" if times < j.need else "")
            for j in self.outdoors.catalog.jobs.values()
        ]
        embed = discord.Embed(
            title="💼 找工作", description=f"{self.owner} 已工作 **{times}** 次，每小時可以工作一次\n\n" + "\n".join(lines)
            + (f"\n\n{self.note}" if self.note else ""), color=PLAYING,
        )
        return embed.set_footer(text=f"餘額 {self.wallet.balance(self.guild, self.user):,}")

    def build(self) -> None:
        self.clear_items()
        times = self.outdoors.worked(self.guild, self.user)
        jobs = self.outdoors.catalog.jobs

        def work(name: str) -> str:
            wage = self.outdoors.work(self.guild, self.user, jobs[name], now())
            return f"💵 當了一小時的{name}，領到 **{wage:,}** 元"

        options = [discord.SelectOption(label=f"{j.emoji} {j.name}", value=j.name, description=f"約 {j.wage:,} 元") for j in jobs.values() if times >= j.need]
        self.select("選擇工作", options[::-1], 0, work)


class BagPanel(OwnPanel):
    def embed(self) -> discord.Embed:
        bag = self.outdoors.bag(self.guild, self.user)
        lines = [f"{label(x)} ×{n}　每個 {x.price:,} 元" for x, n in list(bag.items())[:40]]
        text = "\n".join(lines) or "背包是空的，去 `/釣魚` 或 `/打獵` 吧。"
        if bag:
            text += f"\n\n總共可以賣 **{sum(x.price * n for x, n in bag.items()):,}** 元"
        embed = discord.Embed(title=f"🎒 {self.owner} 的背包", description=text + (f"\n\n{self.note}" if self.note else ""), color=PLAYING)
        return embed.set_footer(text=f"餘額 {self.wallet.balance(self.guild, self.user):,}")

    def build(self) -> None:
        self.clear_items()
        bag = self.outdoors.bag(self.guild, self.user)

        def sell(item: str | None = None) -> str:
            n, money = self.outdoors.sell(self.guild, self.user, item)
            return f"💰 賣掉 {n} 個，收入 **{money:,}** 元"

        options = [discord.SelectOption(label=f"{label(x)} ×{n}", value=x.id, description=f"共 {x.price * n:,} 元") for x, n in bag.items()]
        self.select("賣掉一種（全部數量）", options, 0, sell)
        if bag:
            async def sell_all(interaction: discord.Interaction):
                await self.perform(interaction, sell)

            self.button("全部賣掉", Style.danger, "💰", sell_all, 1)


def tank_embed(owner: str, tank: Tank, note: str = "", balance: int | None = None) -> discord.Embed:
    fish = "、".join(f"{label(f)}" + (f" ×{n}" if n > 1 else "") for f, n in tank.fish.items()) or "還沒有魚"
    text = f"{fish}\n\n{tank.size} / {tank.capacity} 隻｜每天門票收入 {tank.daily:,.1f} 元"
    if balance is not None:
        text += f"｜可領 **{int(tank.earned):,}** 元"
    embed = discord.Embed(title=f"🐠 {owner} 的水族箱", description=text + (f"\n\n{note}" if note else ""), color=0x2196F3)
    if balance is not None:
        embed.set_footer(text=f"餘額 {balance:,}｜門票是魚價總和的 {TICKET_PERCENT}%，最多累積一天")
    return embed.set_image(url="attachment://aquarium.gif")


def tank_file(tank: Tank) -> discord.File:
    return image_file(draw_aquarium(tank.fish), "aquarium.gif")


class AquariumPanel(OwnPanel):
    @property
    def tank(self) -> Tank:
        return self.outdoors.tank(self.guild, self.user, now())

    def embed(self) -> discord.Embed:
        return tank_embed(self.owner, self.tank, self.note, self.wallet.balance(self.guild, self.user))

    def files(self) -> list[discord.File]:
        return [tank_file(self.tank)]

    def build(self) -> None:
        self.clear_items()
        tank, world = self.tank, self.outdoors

        def stock(item: str) -> str:
            fish, n = world.stock(self.guild, self.user, item, now())
            return f"💧 放進 {n} 隻{fish.name}"

        def scoop(item: str) -> str:
            return f"🥅 撈出一隻{world.scoop(self.guild, self.user, item, now()).name}，已放回背包"

        bag = [discord.SelectOption(label=f"{label(x)} ×{n}", value=x.id) for x, n in world.bag(self.guild, self.user).items() if x.tank]
        self.select("從背包放進水族箱", bag, 0, stock)
        self.select("撈出一隻", [discord.SelectOption(label=f"{label(x)} ×{n}", value=x.id) for x, n in tank.fish.items()], 1, scoop)

        def simple(action):
            async def press(interaction: discord.Interaction):
                await self.perform(interaction, action)

            return press

        self.button("領門票", Style.success, "🎟️", simple(
            lambda: f"🎟️ 領到門票收入 **{world.collect(self.guild, self.user, now()):,}** 元"), 2)
        if tank.capacity in EXPANSIONS:
            self.button(f"擴建（{EXPANSIONS[tank.capacity]:,} 元）", Style.secondary, "🔨", simple(
                lambda: f"🔨 擴建完成，花費 {world.expand(self.guild, self.user, now()):,} 元"), 2)


@app_commands.guild_only()
class OutdoorCog(commands.Cog):
    def __init__(self, bot):
        self.outdoors = Outdoors(bot.wallet, catalog())

    async def open(self, interaction: discord.Interaction, panel: Panel, **options) -> None:
        await interaction.response.send_message(embed=panel.embed(), files=panel.files(), view=panel, **options)

    @app_commands.command(name="釣魚", description="每 5 分鐘一次，看到上鉤了再收竿")
    async def fish(self, interaction: discord.Interaction):
        self.outdoors.cast(interaction.guild_id, interaction.user.id, now())
        await FishingRod(self.outdoors, interaction).run()

    @app_commands.command(name="打獵", description="每 30 分鐘一次，越危險的地區獵物越值錢")
    async def hunt(self, interaction: discord.Interaction):
        panel = HuntPanel(self.outdoors, interaction)
        await interaction.response.send_message(embed=panel.embed(), view=panel)

    @app_commands.command(name="工作", description="每小時一次，做越多次能找到薪水越高的工作")
    async def work(self, interaction: discord.Interaction):
        await self.open(interaction, WorkPanel(self.outdoors, interaction))

    @app_commands.command(name="背包", description="查看並賣掉釣到的魚和獵物")
    async def bag(self, interaction: discord.Interaction):
        await self.open(interaction, BagPanel(self.outdoors, interaction), ephemeral=True)

    @app_commands.command(name="水族箱", description="把釣到的魚養起來賺門票，也可以參觀別人的")
    @app_commands.rename(member="成員")
    @app_commands.describe(member="不填則打開自己的")
    async def aquarium(self, interaction: discord.Interaction, member: discord.Member | None = None):
        if member is None or member.id == interaction.user.id:
            await self.open(interaction, AquariumPanel(self.outdoors, interaction))
            return
        tank = self.outdoors.tank(interaction.guild_id, member.id, now())
        await interaction.response.send_message(embed=tank_embed(member.display_name, tank), file=tank_file(tank))


async def setup(bot):
    await bot.add_cog(OutdoorCog(bot))
