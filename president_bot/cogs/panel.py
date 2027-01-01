"""可以重複操作的面板。"""

import logging

import discord

from ..wallet import UserError
from .boards import whisper

log = logging.getLogger(__name__)
Style = discord.ButtonStyle


class Panel(discord.ui.View):
    """操作後更新同一則訊息，並顯示這次的結果。"""

    def __init__(self, wallet, interaction: discord.Interaction):
        super().__init__(timeout=300)
        self.wallet = wallet
        self.latest = interaction
        self.guild = interaction.guild_id
        self.note = ""

    def embed(self) -> discord.Embed:
        raise NotImplementedError

    def build(self) -> None:
        raise NotImplementedError

    def files(self) -> list[discord.File]:
        return []

    async def perform(self, interaction: discord.Interaction, action) -> None:
        """action 回傳結果文字。"""
        try:
            self.note = action()
        except UserError as error:
            await whisper(interaction, str(error))
            return
        await self.show(interaction)

    async def show(self, interaction: discord.Interaction) -> None:
        self.latest = interaction
        self.build()
        await interaction.response.edit_message(embed=self.embed(), attachments=self.files(), view=self)

    def button(self, label: str, style: Style, emoji: str, callback, row: int) -> None:
        item = discord.ui.Button(label=label, style=style, emoji=emoji, row=row)
        item.callback = callback
        self.add_item(item)

    async def on_timeout(self) -> None:
        try:
            await self.latest.edit_original_response(view=None)
        except discord.HTTPException:
            log.debug("面板逾時後無法更新")


class OwnPanel(Panel):
    """只有本人能操作的面板。"""

    def __init__(self, wallet, interaction: discord.Interaction):
        super().__init__(wallet, interaction)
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
