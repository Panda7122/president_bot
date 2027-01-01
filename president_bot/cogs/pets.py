import time

import discord
from discord import app_commands
from discord.ext import commands

from ..catalog import catalog
from ..pets import HEALTHY, MAX_NAME, Pet, PetError, Pets, level_exp
from .boards import TextModal, whisper
from .panel import Panel, Style


def bar(value: float) -> str:
    filled = round(value / 10)
    return ("🟩" if value >= HEALTHY else "🟥") * filled + "⬛" * (10 - filled) + f" {value:.0f}"


def pet_embed(owner: str, pet: Pet, note: str = "", balance: int | None = None) -> discord.Embed:
    stage, level = pet.stage, pet.level
    lines = [
        f"{stage.emoji} {stage.name}　**Lv.{level}**　經驗 {pet.exp:,} / {level_exp(level + 1):,}",
        f"飽食度 {bar(pet.satiety)}", f"心　情 {bar(pet.mood)}",
    ]
    if not pet.healthy:
        lines.append(f"⚠️ 狀態不好，停止成長中。飽食度和心情都要達到 {HEALTHY}。")
    if following := next((s for s in pet.species.stages if s.level > level), None):
        lines.append(f"Lv.{following.level} 會再長大")
    embed = discord.Embed(
        title=f"{discord.utils.escape_markdown(pet.name)}（{owner} 的寵物）", description="\n".join(lines) + (f"\n\n{note}" if note else ""),
        color=0xFF8A65,
    )
    if stage.image:
        embed.set_image(url=f"attachment://pet{stage.image.suffix.lower()}")
    if balance is not None:
        embed.set_footer(text=f"餘額 {balance:,}")
    return embed


def pet_files(pet: Pet) -> list[discord.File]:
    image = pet.stage.image
    return [discord.File(image, f"pet{image.suffix.lower()}")] if image else []


class PetPanel(Panel):
    def __init__(self, pets: Pets, interaction: discord.Interaction):
        super().__init__(pets.wallet, interaction)
        self.pets = pets
        self.user, self.owner = interaction.user.id, interaction.user.display_name
        self.build()

    @property
    def pet(self) -> Pet:
        return self.pets.need(self.guild, self.user, int(time.time()))

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.user.id != self.user:
            await whisper(interaction, "這是別人的寵物，用 `/寵物 查看` 打開自己的。")
            return False
        try:
            self.pet
        except PetError as error:  # 面板還開著就放生了
            await whisper(interaction, str(error))
            return False
        return True

    def embed(self) -> discord.Embed:
        return pet_embed(self.owner, self.pet, self.note, self.wallet.balance(self.guild, self.user))

    def files(self) -> list[discord.File]:
        return pet_files(self.pet)

    def build(self) -> None:
        self.clear_items()
        foods = self.pets.catalog.foods
        select = discord.ui.Select(
            placeholder="餵食", row=0,
            options=[
                discord.SelectOption(
                    label=f.name, value=f.name, emoji=f.emoji,
                    description=f"{f.price:,} 元，飽食度 +{f.satiety}" + (f"，心情 +{f.mood}" if f.mood else ""),
                )
                for f in foods.values()
            ],
        )

        async def feed(interaction: discord.Interaction):
            food = foods[select.values[0]]
            await self.care(interaction, f"{food.emoji} 吃了{food.name}", lambda now: self.pets.feed(self.guild, self.user, food, now))

        select.callback = feed
        self.add_item(select)
        self.button("陪玩", Style.success, "🎾", self.play, 1)
        self.button("改名", Style.secondary, "✏️", self.ask_name, 1)
        self.button("重新整理", Style.secondary, "🔄", self.refresh, 1)

    async def care(self, interaction: discord.Interaction, text: str, action) -> None:
        def perform() -> str:
            before = self.pet
            gained = action(int(time.time()))
            after, note = self.pet, f"{text}，經驗 +{gained}"
            if after.level > before.level:
                note += f"\n🎉 升到 Lv.{after.level}！"
            if after.stage != before.stage:
                note += f"\n✨ {discord.utils.escape_markdown(after.name)}長大成{after.stage.name}了！"
            return note

        await self.perform(interaction, perform)

    async def play(self, interaction: discord.Interaction):
        await self.care(interaction, "🎾 玩得很開心", lambda now: self.pets.play(self.guild, self.user, now))

    async def ask_name(self, interaction: discord.Interaction):
        async def rename(answer: discord.Interaction, name: str):
            await self.perform(answer, lambda: f"✏️ 改名為{discord.utils.escape_markdown(self.pets.rename(self.guild, self.user, name))}")

        await interaction.response.send_modal(TextModal("幫寵物改名", "新名字", f"最多 {MAX_NAME} 個字", rename))

    async def refresh(self, interaction: discord.Interaction):
        self.note = ""
        await self.show(interaction)


@app_commands.guild_only()
class PetCog(commands.GroupCog, group_name="寵物", group_description="領養並照顧寵物"):
    def __init__(self, bot):
        self.pets = Pets(bot.wallet, catalog())

    async def species_names(self, interaction: discord.Interaction, current: str) -> list[app_commands.Choice[str]]:
        found = [p for p in self.pets.catalog.pets.values() if current.strip().lower() in p.name.lower()]
        return [app_commands.Choice(name=f"{p.name}（{p.price:,} 元）", value=p.id) for p in found[:25]]

    async def open(self, interaction: discord.Interaction, note: str = "") -> None:
        panel = PetPanel(self.pets, interaction)
        panel.note = note
        await interaction.response.send_message(embed=panel.embed(), files=panel.files(), view=panel)

    @app_commands.command(name="領養", description="花錢領養一隻寵物，一次只能養一隻")
    @app_commands.rename(species="種類", name="名字")
    @app_commands.describe(name=f"最多 {MAX_NAME} 個字")
    @app_commands.autocomplete(species=species_names)
    async def adopt(self, interaction: discord.Interaction, species: str, name: app_commands.Range[str, 1, MAX_NAME]):
        found = self.pets.find(species)
        self.pets.adopt(interaction.guild_id, interaction.user.id, found, name, int(time.time()))
        await self.open(interaction, f"🎉 領養成功，花費 {found.price:,} 元")

    @app_commands.command(name="查看", description="照顧自己的寵物，或看看別人的")
    @app_commands.rename(member="成員")
    @app_commands.describe(member="不填則打開自己的")
    async def view(self, interaction: discord.Interaction, member: discord.Member | None = None):
        if member is None or member.id == interaction.user.id:
            self.pets.need(interaction.guild_id, interaction.user.id, int(time.time()))
            await self.open(interaction)
            return
        pet = self.pets.get(interaction.guild_id, member.id, int(time.time()))
        if pet is None:
            await interaction.response.send_message(f"{member.mention} 沒有養寵物。", ephemeral=True)
            return
        await interaction.response.send_message(embed=pet_embed(member.display_name, pet), files=pet_files(pet))

    @app_commands.command(name="放生", description="和寵物道別，等級不會保留，也不退費")
    @app_commands.rename(name="名字")
    @app_commands.describe(name="輸入寵物的名字確認")
    async def release(self, interaction: discord.Interaction, name: str):
        self.pets.release(interaction.guild_id, interaction.user.id, name)
        await interaction.response.send_message(f"👋 {interaction.user.mention} 放生了{discord.utils.escape_markdown(name)}")


async def setup(bot):
    await bot.add_cog(PetCog(bot))
