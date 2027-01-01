import asyncio
import time

import discord
from discord import app_commands
from discord.ext import commands

from ..catalog import catalog
from ..pets import CLEAN_COST, HEALTHY, MAX_NAME, MAX_PETS, SETTLE, Gear, Pet, PetError, Pets, climate, level_exp, wan
from ..stores import Settings
from ..wallet import UserError
from ..weather import LIVE
from .boards import TextModal, admin_only, whisper
from .estate import EstatePanel
from .graves import GravePanel
from .lobby import SETTING
from .panel import Panel, Style


def bar(value: float) -> str:
    filled = round(value / 10)
    return ("🟩" if value >= HEALTHY else "🟥") * filled + "⬛" * (10 - filled) + f" {value:.0f}"


UNITS = {"heat": "+{}°C", "cool": "-{}°C", "humid": "+{}%", "dry": "-{}%"}  # 可以調整強度的設備
EFFECTS = {
    "heat": "最多加溫 {}°C", "cool": "最多降溫 {}°C", "humid": "最多加濕 {}%", "dry": "最多除濕 {}%",
    "controller": "自動控制溫度與濕度設備", "box": "隔絕 {}% 的天氣變化", "toy": "心情下降減少 {}%",
}


def strength(pet: Pet, gear: Gear) -> str:
    if gear.item.type not in UNITS:
        return ""
    return " 自動" if pet.working("controller", pet.now) else " " + UNITS[gear.item.type].format(gear.power)


def pet_embed(owner: str, pet: Pet, note: str = "", balance: int | None = None, index: int = 1) -> discord.Embed:
    stage, level, s = pet.stage, pet.level, pet.species
    lines = [
        f"{stage.emoji} {stage.name}　**Lv.{level}**　經驗 {pet.exp:,} / {level_exp(level + 1):,}",
        f"健　康 {bar(pet.health)}", f"飽食度 {bar(pet.satiety)}", f"心　情 {bar(pet.mood)}", f"清　潔 {bar(pet.clean)}",
    ]
    if s.temp or s.humid:
        now, future, (outside, damp) = pet.environment(), pet.forecast(), climate(pet.now, pet.home)
        for icon, title, unit, suited, value, (least, most) in zip("🌡💧", ("溫度", "濕度"), ("°C", "%"), (s.temp, s.humid), now, future):
            if suited:
                fine = suited[0] <= value <= suited[1]
                lines.append(
                    f"{icon} {title} **{value:.1f}{unit}** {'✅' if fine else '⚠️'}　適合 {suited[0]:g} 到 {suited[1]:g}{unit}\n"
                    f"　未來一天 {least:.1f} 到 {most:.1f}{unit}" + ("　⚠️ 會超出範圍" if least < suited[0] or most > suited[1] else "")
                )
        lines.append(f"{LIVE.describe(pet.home, pet.now) or '🌤️ 模擬天氣'}　{pet.home.name if pet.home else '台北室外'} {outside:.1f}°C，濕度 {damp:.0f}%（沒有設備時）")
        if pet.settling:
            lines.append(f"📦 適應期到 <t:{pet.arrived + SETTLE}:R>，請先把環境準備好")
    for g in pet.gear:
        lines.append(f"{g.item.emoji} {g.item.name}{strength(pet, g)}　" + (f"<t:{g.expires}:R> 壞掉" if g.expires > pet.now else "❌ 已經壞了"))
    if pet.lonely_at:
        lines.append(f"👀 <t:{pet.lonely_at}:R> 前要再來看牠，不然會暴斃")
    if pet.illness:
        lines.append(f"{pet.illness.emoji} 生病了：**{pet.illness.name}**　{pet.illness.text}")
    if pet.vaccine > pet.now:
        lines.append(f"💉 預防針有效到 <t:{pet.vaccine}:D>")
    lines += [f"🚨 {worry}" for worry in pet.worries()]
    if not pet.healthy:
        lines.append(f"⚠️ 停止成長中，不能生病，而且健康、飽食度和心情都要達到 {HEALTHY}")
    if following := next((x for x in s.stages if x.level > level), None):
        lines.append(f"Lv.{following.level} 會再長大")
    if s.note:
        lines.append(f"*{s.note}*")
    embed = discord.Embed(
        title=f"{discord.utils.escape_markdown(pet.name)}（{owner} 的{s.name}）", description="\n".join(lines) + (f"\n\n{note}" if note else ""),
        color=0xFF8A65,
    )
    if stage.image:
        embed.set_image(url=f"attachment://pet{index}{stage.image.suffix.lower()}")
    if balance is not None:
        embed.set_footer(text=f"餘額 {balance:,}" + ("｜天氣資料：Open-Meteo.com" if s.temp or s.humid else ""))
    return embed


def pet_files(pet: Pet, index: int = 1) -> list[discord.File]:
    image = pet.stage.image
    return [discord.File(image, f"pet{index}{image.suffix.lower()}")] if image else []


class PetPanel(Panel):
    """打開或操作面板都算是來看寵物。開著時會自動更新數字。"""

    UPDATE_SECONDS = 30

    def __init__(self, pets: Pets, interaction: discord.Interaction, pet_id: int | None = None):
        super().__init__(pets.wallet, interaction)
        self.pets = pets
        self.user, self.owner = interaction.user.id, interaction.user.display_name
        self.pet_id = pets.need(self.guild, self.user, int(time.time()), pet_id).id
        self.gear: str | None = None  # 正在調整的設備
        self.page = "care"
        self.treatment: str | None = None  # 正在考慮的治療
        pets.visit(self.pet)
        self.build()

    @property
    def pet(self) -> Pet:
        return self.pets.need(self.guild, self.user, int(time.time()), self.pet_id)

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.user.id != self.user:
            await whisper(interaction, "這是別人的寵物，用 `/寵物 查看` 打開自己的。")
            return False
        try:
            self.pet
        except PetError as error:  # 面板還開著就死掉或放生了
            await whisper(interaction, str(error))
            return False
        return True

    def embed(self) -> discord.Embed:
        return pet_embed(self.owner, self.pet, self.note, self.wallet.balance(self.guild, self.user))

    def files(self) -> list[discord.File]:
        return pet_files(self.pet)

    def menu(self, placeholder: str, options: list[discord.SelectOption], row: int, callback) -> None:
        select = discord.ui.Select(placeholder=placeholder, options=options, row=row)
        select.callback = lambda interaction: callback(interaction, select.values[0])
        self.add_item(select)

    def build(self) -> None:
        self.clear_items()
        pet = self.pet
        if self.page == "gear":
            self.build_gear(pet)
            return
        if self.page == "vet":
            self.build_vet(pet)
            return
        self.menu("餵食", [
            discord.SelectOption(
                label=f"{f.emoji} {f.name}", value=f.name, description=f"{f.price:,} 元，飽食度 +{f.satiety}" + (f"，心情 +{f.mood}" if f.mood else ""),
            )
            for f in self.pets.foods(pet.species)
        ], 0, self.feed)
        self.button("陪玩", Style.success, "🎾", self.play, 1)
        self.button(f"清理（{CLEAN_COST} 元）", Style.success, "🧹", self.tidy, 1)
        self.button("設備", Style.primary, "🔧", self.make_page("gear"), 1)
        self.button("獸醫", Style.danger if pet.illness else Style.primary, "🏥", self.make_page("vet"), 1)
        self.button("改名", Style.secondary, "✏️", self.ask_name, 2)
        self.button("重新整理", Style.secondary, "🔄", self.refresh, 2)
        others = self.pets.of(self.guild, self.user, pet.now)
        if len(others) > 1:
            self.menu("換一隻寵物", [
                discord.SelectOption(label=f"{p.stage.emoji} {p.name}", value=str(p.id), description=f"{p.species.name} Lv.{p.level}", default=p.id == pet.id)
                for p in others[:25]
            ], 3, self.switch)

    def build_gear(self, pet: Pet) -> None:
        owned = {g.item.id: g for g in pet.gear}
        options = [
            discord.SelectOption(
                label=f"{e.emoji} {e.name}" + ("（延長壽命）" if e.id in owned else ""), value=e.id,
                description=f"{e.price:,} 元，{EFFECTS[e.type].format(e.power)}，可用 {e.days} 天",
            )
            for e in self.pets.catalog.equipment.values() if e.fits(pet.species)
        ]
        if options:
            self.menu("購買設備", options, 0, self.buy_gear)
        knobs = [g for g in pet.gear if g.item.type in UNITS]
        if knobs and not pet.working("controller", pet.now):
            if self.gear not in {g.item.id for g in knobs}:
                self.gear = knobs[0].item.id
            self.menu("選擇要調整的設備", [
                discord.SelectOption(label=f"{g.item.emoji} {g.item.name}{strength(pet, g)}", value=g.item.id, default=g.item.id == self.gear)
                for g in knobs
            ], 1, self.choose_gear)
            for change, emoji in ((-5, "⏬"), (-1, "🔽"), (1, "🔼"), (5, "⏫")):
                self.button(f"強度 {change:+d}", Style.primary, emoji, self.make_adjust(change), 2)
        self.button("返回", Style.secondary, "↩️", self.make_page("care"), 3)

    def build_vet(self, pet: Pet) -> None:
        options = self.pets.treatments(pet)
        if self.treatment not in {x.id for x in options}:
            self.treatment = None
        if options:
            self.menu("選擇治療", [
                discord.SelectOption(
                    label=f"{x.emoji} {x.name}", value=x.id, default=x.id == self.treatment,
                    description=f"{pet.fee(x):,} 元，成功率 {pet.odds(x)[0]}%" + (f"，失敗時死亡率 {pet.odds(x)[1]}%" if x.danger else ""),
                )
                for x in options
            ], 0, self.consider)
        if self.treatment:
            chosen = self.pets.catalog.treatments[self.treatment]
            self.button(f"確定{chosen.name}（{pet.fee(chosen):,} 元）", Style.danger if chosen.danger else Style.success, chosen.emoji, self.treat, 1)
        self.button("返回", Style.secondary, "↩️", self.make_page("care"), 1)

    async def consider(self, interaction: discord.Interaction, item: str):
        self.treatment = item
        x, pet = self.pets.catalog.treatments[item], self.pet
        success, danger = pet.odds(x)
        note = f"{x.emoji} **{x.name}**　{x.text}\n費用 {pet.fee(x):,} 元｜成功率 **{success}%**｜失敗時死亡率 **{danger}%**"
        if danger:
            note += f"\n整體死亡機率約 **{(100 - success) * danger / 100:.0f}%**。健康越低風險越高，可以先做一般診療。沒有成功不退費。"
        await self.perform(interaction, lambda: note)

    async def treat(self, interaction: discord.Interaction):
        x = self.pets.catalog.treatments[self.treatment]
        try:
            pet = self.pet
            result = self.pets.treat(pet, x)
        except UserError as error:
            await whisper(interaction, str(error))
            return
        name = discord.utils.escape_markdown(pet.name)
        if result == "death":
            self.stop()
            text = f"{x.name}失敗，**{name}**沒有再醒來……\n已經安置在 `/寵物 靈骨塔`。"
            await interaction.response.edit_message(embed=discord.Embed(title="🪦 手術失敗", description=text, color=0x607D8B), attachments=[], view=None)
            return
        self.treatment = None
        await self.perform(interaction, lambda: f"✅ {x.name}成功！" if result == "success" else f"❌ {x.name}沒有成功，{name}更虛弱了，可以再試一次")

    async def care(self, interaction: discord.Interaction, text: str, action) -> None:
        def perform() -> str:
            before = self.pet
            gained = action(before)
            after, note = self.pet, f"{text}，經驗 +{gained}"
            if after.level > before.level:
                note += f"\n🎉 升到 Lv.{after.level}！"
            if after.stage != before.stage:
                note += f"\n✨ {discord.utils.escape_markdown(after.name)}長大成{after.stage.name}了！"
            return note

        await self.perform(interaction, perform)

    async def feed(self, interaction: discord.Interaction, name: str):
        food = self.pets.catalog.foods[name]
        await self.care(interaction, f"{food.emoji} 吃了{food.name}", lambda pet: self.pets.feed(pet, food))

    async def play(self, interaction: discord.Interaction):
        await self.care(interaction, "🎾 玩得很開心", self.pets.play)

    async def tidy(self, interaction: discord.Interaction):
        await self.care(interaction, "🧹 環境變乾淨了", self.pets.tidy)

    def make_page(self, page: str):
        async def turn(interaction: discord.Interaction):
            self.page = page
            await self.refresh(interaction)

        return turn

    async def buy_gear(self, interaction: discord.Interaction, item: str):
        gear = self.pets.catalog.equipment[item]

        def buy() -> str:
            self.pets.equip(self.pet, gear)
            self.gear = item if gear.type in UNITS else self.gear
            adjustable = gear.type in UNITS and not self.pet.working("controller", time.time())
            return f"🛒 裝好了{gear.emoji} {gear.name}" + ("，記得調整強度" if adjustable else "")

        await self.perform(interaction, buy)

    async def choose_gear(self, interaction: discord.Interaction, item: str):
        self.gear = item
        await self.refresh(interaction)

    def make_adjust(self, change: int):
        async def adjust(interaction: discord.Interaction):
            gear = self.pets.catalog.equipment[self.gear]
            await self.perform(
                interaction, lambda: f"{gear.emoji} {gear.name}調整為 {UNITS[gear.type].format(self.pets.adjust(self.pet, gear, change))}"
            )

        return adjust

    async def live(self) -> None:
        """面板開著時定期更新數字。自動更新不算主人來看牠。"""
        while True:
            await asyncio.sleep(self.UPDATE_SECONDS)
            if self.is_finished():
                return
            try:
                await self.latest.edit_original_response(embed=self.embed())
            except (PetError, discord.HTTPException):  # 寵物不在了，或訊息被刪除
                return

    async def switch(self, interaction: discord.Interaction, pet_id: str):
        def change() -> str:
            self.pet_id = self.pets.need(self.guild, self.user, int(time.time()), int(pet_id)).id
            self.pets.visit(self.pet)
            return ""

        await self.perform(interaction, change)

    async def ask_name(self, interaction: discord.Interaction):
        async def rename(answer: discord.Interaction, name: str):
            await self.perform(answer, lambda: f"✏️ 改名為{discord.utils.escape_markdown(self.pets.rename(self.pet, name))}")

        await interaction.response.send_modal(TextModal("幫寵物改名", "新名字", f"最多 {MAX_NAME} 個字", rename))

    async def refresh(self, interaction: discord.Interaction):
        def visit() -> str:
            self.pets.visit(self.pet)
            return ""

        await self.perform(interaction, visit)


@app_commands.guild_only()
class PetCog(commands.GroupCog, group_name="寵物", group_description="領養並照顧寵物"):
    def __init__(self, bot):
        self.bot, self.pets, self.settings = bot, Pets(bot.wallet, catalog()), Settings(bot.wallet)
        self.updates: set[asyncio.Task] = set()

    async def cog_unload(self):
        for task in self.updates:
            task.cancel()

    async def species_names(self, interaction: discord.Interaction, current: str) -> list[app_commands.Choice[str]]:
        found = [p for p in self.pets.catalog.pets.values() if current.strip().lower() in p.name.lower()]
        return [app_commands.Choice(name=f"{p.name}（{wan(p.price)}）", value=p.id) for p in found[:25]]

    async def open(self, interaction: discord.Interaction, note: str = "", pet_id: int | None = None, page: str = "care") -> None:
        panel = PetPanel(self.pets, interaction, pet_id)
        panel.page = page
        panel.build()
        panel.note = note
        await interaction.response.send_message(embed=panel.embed(), files=panel.files(), view=panel)
        task = asyncio.create_task(panel.live())
        self.updates.add(task)
        task.add_done_callback(self.updates.discard)

    @app_commands.command(name="領養", description=f"花錢領養一隻寵物，沒有房子時最多養 {MAX_PETS} 隻")
    @app_commands.rename(species="種類", name="名字")
    @app_commands.describe(name=f"最多 {MAX_NAME} 個字")
    @app_commands.autocomplete(species=species_names)
    async def adopt(self, interaction: discord.Interaction, species: str, name: app_commands.Range[str, 1, MAX_NAME]):
        found = self.pets.find(species)
        pet_id = self.pets.adopt(interaction.guild_id, interaction.user.id, found, name, int(time.time()))
        await self.open(interaction, f"🎉 領養成功，花費 {wan(found.price)}", pet_id)

    @app_commands.command(name="查看", description="照顧自己的寵物，或看看別人的")
    @app_commands.rename(member="成員")
    @app_commands.describe(member="不填則打開自己的")
    async def view(self, interaction: discord.Interaction, member: discord.Member | None = None):
        if member is None or member.id == interaction.user.id:
            await self.open(interaction)
            return
        pets = self.pets.of(interaction.guild_id, member.id, int(time.time()))[:10]
        if not pets:
            await interaction.response.send_message(f"{member.mention} 沒有養寵物。", ephemeral=True)
            return
        await interaction.response.send_message(
            embeds=[pet_embed(member.display_name, p, index=i) for i, p in enumerate(pets, 1)],
            files=[f for i, p in enumerate(pets, 1) for f in pet_files(p, i)],
        )

    @app_commands.command(name="放生", description="和寵物道別，等級不會保留，也不退費")
    @app_commands.rename(name="名字")
    @app_commands.describe(name="輸入寵物的名字確認")
    async def release(self, interaction: discord.Interaction, name: str):
        self.pets.release(interaction.guild_id, interaction.user.id, name)
        await interaction.response.send_message(f"👋 {interaction.user.mention} 放生了{discord.utils.escape_markdown(name)}")

    @app_commands.command(name="獸醫", description="幫寵物治病、動手術或打預防針")
    async def vet(self, interaction: discord.Interaction):
        pets = self.pets.of(interaction.guild_id, interaction.user.id, int(time.time()))
        sick = min(pets, key=lambda x: (x.illness is None, x.health), default=None)  # 先看最需要治療的
        await self.open(interaction, pet_id=sick and sick.id, page="vet")

    @app_commands.command(name="靈骨塔", description="探望過世的寵物，可以上香、買塔位與留言")
    @app_commands.rename(member="飼主")
    @app_commands.describe(member="不填則顯示整個伺服器")
    async def columbarium(self, interaction: discord.Interaction, member: discord.Member | None = None):
        panel = GravePanel(self.pets.graves, interaction, member)
        await interaction.response.send_message(embed=panel.embed(), view=panel)

    @app_commands.command(name="房地產", description="買房或租房，地點會影響寵物的環境")
    async def homes(self, interaction: discord.Interaction):
        panel = EstatePanel(self.pets, interaction)
        await interaction.response.send_message(embed=panel.embed(), view=panel, ephemeral=True)

    @app_commands.command(name="設定大廳", description="管理員：設定寵物拍賣與卡牌掉落的頻道，不填則停止")
    @app_commands.rename(channel="頻道")
    async def set_lobby(self, interaction: discord.Interaction, channel: discord.TextChannel | None = None):
        if not await admin_only(interaction):
            return
        self.settings.set(interaction.guild_id, SETTING, str(channel.id) if channel else "")
        self.bot.get_cog("LobbyCog").forget(interaction.guild_id)
        text = f"🏛️ {channel.mention} 會不定時出現寵物拍賣與卡牌，寵物過世也會在這裡公告" if channel else "大廳不會再出現寵物拍賣與卡牌"
        await interaction.response.send_message(text)

    @app_commands.command(name="拍賣", description="管理員：在這個頻道立刻拍賣一隻隨機寵物")
    async def auction(self, interaction: discord.Interaction):
        if await admin_only(interaction):
            await interaction.response.defer(ephemeral=True)
            await self.bot.get_cog("LobbyCog").start_auction(interaction.guild_id, interaction.channel)
            await interaction.followup.send("已開始拍賣", ephemeral=True)


async def setup(bot):
    await bot.add_cog(PetCog(bot))
