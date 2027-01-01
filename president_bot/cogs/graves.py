"""靈骨塔面板，由 /寵物 靈骨塔 開啟。所有人都能參觀和上香。"""

import time

import discord

from ..graves import MAX_WORDS, Grave, Graves
from ..pets import wan
from .boards import TextModal
from .panel import Panel, Style


def clean(text: str) -> str:
    return discord.utils.escape_markdown(text)


class GravePanel(Panel):
    def __init__(self, graves: Graves, interaction: discord.Interaction, member: discord.Member | None):
        super().__init__(graves.wallet, interaction)
        self.graves, self.member = graves, member
        self.grave_id: int | None = None
        self.build()

    @property
    def grave(self) -> Grave | None:
        return self.graves.get(self.guild, self.grave_id) if self.grave_id else None

    def embed(self) -> discord.Embed:
        embed = discord.Embed(title="🛕 寵物靈骨塔", color=0x90A4AE)
        if g := self.grave:
            stage = g.species.stage(g.level)
            days = max(1, -(-(g.died - g.arrived) // 86_400))
            lines = [
                f"{stage.emoji} **{clean(g.name)}**　{g.species.name} Lv.{g.level}", f"飼主 <@{g.user}>",
                f"<t:{g.arrived}:D> – <t:{g.died}:D>，陪伴了 {days} 天", clean(g.cause),
                f"{g.niche.emoji} {g.niche.name}" if g.niche else "🕯️ 暫時安置區", f"香火 **{g.incense:,}**",
            ]
            if g.words:
                lines.append(f"\n「{clean(g.words)}」")
            if stage.image:
                embed.set_thumbnail(url=f"attachment://pet{stage.image.suffix.lower()}")
        else:
            lines = [
                f"{g.niche.emoji if g.niche else '🕯️'} {g.species.stage(g.level).emoji} **{clean(g.name)}**（<@{g.user}>）　<t:{g.died}:d>　香火 {g.incense:,}"
                for g in self.graves.list(self.guild, self.member and self.member.id)
            ] or ["目前沒有寵物長眠在這裡。"]
        embed.description = "\n".join(lines) + (f"\n\n{self.note}" if self.note else "")
        return embed

    def files(self) -> list[discord.File]:
        grave = self.grave
        image = grave and grave.species.stage(grave.level).image
        return [discord.File(image, f"pet{image.suffix.lower()}")] if image else []

    def menu(self, placeholder: str, options: list[discord.SelectOption], row: int, action) -> None:
        select = discord.ui.Select(placeholder=placeholder, options=options, row=row)

        async def choose(interaction: discord.Interaction):
            await self.perform(interaction, lambda: action(interaction.user.id, select.values[0]))

        select.callback = choose
        self.add_item(select)

    def build(self) -> None:
        self.clear_items()
        graves = self.graves.list(self.guild, self.member and self.member.id)
        if not graves:
            return

        def look(_: int, grave_id: str) -> str:
            self.grave_id = int(grave_id)
            return ""

        self.menu("探望哪一隻寵物", [
            discord.SelectOption(label=f"{g.species.stage(g.level).emoji} {g.name}", value=str(g.id), description=g.species.name, default=g.id == self.grave_id)
            for g in graves
        ], 0, look)
        if not self.grave_id:
            return
        niches = self.graves.catalog.niches

        def place(user: int, item: str) -> str:
            self.graves.place(self.guild, user, self.grave_id, niches[item])
            return f"{niches[item].emoji} 已經搬到{niches[item].name}，花費 {wan(niches[item].price)}"

        self.menu("購買塔位（飼主）", [
            discord.SelectOption(label=f"{n.emoji} {n.name}", value=n.id, description=f"{wan(n.price)}　{n.text}"[:100]) for n in niches.values()
        ], 1, place)
        self.button("上香", Style.success, "🙏", self.burn, 2)
        self.button("留言（飼主）", Style.secondary, "✏️", self.ask_words, 2)

    async def burn(self, interaction: discord.Interaction):
        def action() -> str:
            self.graves.burn(self.guild, interaction.user.id, self.grave_id, time.time())
            return f"🙏 <@{interaction.user.id}> 上了一炷香"

        await self.perform(interaction, action)

    async def ask_words(self, interaction: discord.Interaction):
        grave_id = self.grave_id

        async def write(answer: discord.Interaction, text: str):
            def action() -> str:
                self.graves.write(self.guild, answer.user.id, grave_id, text)
                return "✏️ 已經留言"

            await self.perform(answer, action)

        await interaction.response.send_modal(TextModal("想對牠說的話", "留言", f"最多 {MAX_WORDS} 個字", write, MAX_WORDS))
