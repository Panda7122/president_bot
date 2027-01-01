import logging

import discord
from discord import app_commands
from discord.ext import commands

from .aliases import add_english
from .config import Config
from .wallet import UserError, Wallet

log = logging.getLogger(__name__)

EXTENSIONS = tuple(
    f"president_bot.cogs.{name}" for name in ("economy", "loans", "casino", "party", "tables", "tickets", "music", "boards", "bigtwo", "mahjong", "town", "heist", "dnd", "cards", "pets", "lobby", "outdoors", "monsters", "shop", "abilities")
)


class PresidentBot(commands.Bot):
    def __init__(self, config: Config):
        intents = discord.Intents.default()
        intents.message_content = config.stocks_enabled  # 分析訊息情緒才需要
        super().__init__(
            command_prefix=commands.when_mentioned,
            intents=intents,
            allowed_mentions=discord.AllowedMentions.none(),
            help_command=None,
        )
        self.config = config
        self.wallet = Wallet(config.database_path)
        self.tree.error(self.on_command_error_reply)

    async def load_all(self) -> None:
        for name in EXTENSIONS:
            await self.load_extension(name)
        if self.config.stocks_enabled:
            await self.load_extension("president_bot.cogs.stocks")
        add_english(self.tree)

    async def setup_hook(self) -> None:
        refunded = self.wallet.refund_open_bets()
        if refunded:
            log.info("已退回 %d 筆上次未結算的賭注", refunded)
        await self.load_all()
        if self.config.guild_id:
            guild = discord.Object(self.config.guild_id)
            self.tree.copy_global_to(guild=guild)
            try:
                await self.tree.sync(guild=guild)
            except discord.Forbidden as error:
                raise SystemExit(self.missing_access_help()) from error
        else:
            await self.tree.sync()

    def missing_access_help(self) -> str:
        permissions = discord.Permissions(
            view_channel=True, send_messages=True, embed_links=True, attach_files=True, connect=True, speak=True,
            manage_roles=True,  # 商店販賣身份組用
        )
        url = discord.utils.oauth_url(
            self.application_id, permissions=permissions, scopes=("bot", "applications.commands")
        )
        return (
            f"無法在伺服器 {self.config.guild_id} 註冊指令，請確認：\n"
            f"1. 機器人已加入該伺服器，可用此連結邀請：\n   {url}\n"
            "2. .env 的 GUILD_ID 是伺服器 ID，不是頻道、使用者或應用程式 ID。"
        )

    async def on_ready(self) -> None:
        log.info("已登入：%s", self.user)
        log.info("所在伺服器：%s", "、".join(g.name for g in self.guilds) or "無")
        guild_id = self.config.guild_id
        if guild_id and self.get_guild(guild_id) is None:
            log.warning("指令已註冊，但機器人本身不在伺服器中。\n%s", self.missing_access_help())
        elif guild_id:
            guild = self.get_guild(guild_id)
            visible = [c.name for c in guild.text_channels if c.permissions_for(guild.me).view_channel]
            log.info("看得到的文字頻道：%s", "、".join(visible) or "無，請檢查頻道權限")

    async def close(self) -> None:
        await super().close()
        self.wallet.close()

    async def on_command_error_reply(
        self, interaction: discord.Interaction, error: app_commands.AppCommandError
    ) -> None:
        original = getattr(error, "original", error)
        if isinstance(original, UserError):
            text = str(original)
        else:
            log.error("指令執行失敗", exc_info=original)
            text = "發生錯誤，請稍後再試。"
        if interaction.response.is_done():
            await interaction.followup.send(text, ephemeral=True)
        else:
            await interaction.response.send_message(text, ephemeral=True)
