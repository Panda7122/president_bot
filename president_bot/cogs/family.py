import asyncio
import io
import logging
import time

import discord
from discord import app_commands
from discord.ext import commands

from ..family import ADOPT, DAILY_PERCENT, MARRY, MAX_CHILDREN, PRICES, REMARRY_SECONDS, Family, Request
from ..family_image import Person, draw_tree, font, members
from ..stores import Settings
from ..wallet import UserError
from .boards import admin_only, whisper
from .panel import Style
from .shop import check_role

log = logging.getLogger(__name__)
PINK = 0xF47FFF
REMARRY = REMARRY_SECONDS // 3600
PROPOSE_SECONDS = 60  # 同一個人多久能提出一次，避免一直通知別人
CHANNEL, ROLE = "family_channel", "family_role"
ANSWERS = {"accept": ("答應", "💖", Style.success), "decline": ("拒絕", "💔", Style.danger), "withdraw": ("收回", "↩️", Style.secondary)}


def people(users: list[int]) -> str:
    return "、".join(f"<@{u}>" for u in users) or "無"


class Answer(discord.ui.DynamicItem[discord.ui.Button], template=r"family:(?P<act>accept|decline|withdraw):(?P<id>\d+)"):
    """求婚與領養的按鈕，編號寫在按鈕裡，所以重新啟動後仍然有效。"""

    def __init__(self, act: str, request_id: int):
        label, emoji, style = ANSWERS[act]
        super().__init__(discord.ui.Button(label=label, emoji=emoji, style=style, custom_id=f"family:{act}:{request_id}"))
        self.act, self.request_id = act, request_id

    @classmethod
    async def from_custom_id(cls, interaction, item, match):
        return cls(match["act"], int(match["id"]))

    async def callback(self, interaction: discord.Interaction):
        await interaction.client.get_cog("FamilyCog").answer(interaction, self.act, self.request_id)


class DivorceView(discord.ui.View):
    def __init__(self, cog: "FamilyCog", partner: int):
        super().__init__(timeout=120)
        self.cog, self.partner = cog, partner

    @discord.ui.button(label="確定離婚", emoji="💔", style=Style.danger)
    async def confirm(self, interaction: discord.Interaction, _):
        family, guild, user = self.cog.family, interaction.guild_id, interaction.user.id
        current = family.partner(guild, user)
        if current is None or current[0] != self.partner:
            await interaction.response.edit_message(content="你們已經不是夫妻了。", view=None)
            return
        family.divorce(guild, user, int(time.time()))
        await interaction.response.edit_message(content=f"💔 你和 <@{self.partner}> 離婚了。", view=None)
        await self.cog.give_role(interaction.guild, [user, self.partner], False)
        await self.cog.announce(interaction.guild, discord.Embed(description=f"💔 <@{user}> 和 <@{self.partner}> 離婚了", color=0x95A5A6))


@app_commands.guild_only()
class FamilyCog(commands.GroupCog, group_name="家族", group_description="結婚、領養與家譜"):
    def __init__(self, bot):
        self.bot, self.family, self.settings = bot, Family(bot.wallet), Settings(bot.wallet)
        self.asked: dict[tuple[int, int], float] = {}

    async def cog_load(self):
        self.bot.add_dynamic_items(Answer)

    async def cog_unload(self):
        self.bot.remove_dynamic_items(Answer)

    # ---------- 共用 ----------
    async def member(self, guild: discord.Guild, user: int) -> discord.Member | None:
        try:
            return guild.get_member(user) or await guild.fetch_member(user)
        except discord.HTTPException:
            return None

    async def give_role(self, guild: discord.Guild, users: list[int], married: bool) -> None:
        role = guild.get_role(int(self.settings.get(guild.id, ROLE) or 0))
        if role is None:
            return
        for user in users:
            member = await self.member(guild, user)
            try:
                if member and married:
                    check_role(guild, role)  # 設定之後權限可能被改過
                    await member.add_roles(role, reason="結婚")
                elif member:
                    await member.remove_roles(role, reason="離婚")
            except (UserError, discord.HTTPException) as error:
                log.warning("無法更新已婚身分組：%s", error)

    async def announce(self, guild: discord.Guild, embed: discord.Embed, here: int | None = None) -> None:
        """在公告頻道發布，已經在同一個頻道顯示過就不重複。"""
        channel = int(self.settings.get(guild.id, CHANNEL) or 0)
        if not channel or channel == here:
            return
        try:
            await self.bot.get_partial_messageable(channel).send(embed=embed)
        except discord.HTTPException as error:
            log.warning("無法發布家族公告：%s", error)

    async def propose(self, interaction: discord.Interaction, kind: str, member: discord.Member) -> None:
        guild, user, now = interaction.guild_id, interaction.user.id, int(time.time())
        if member.bot:
            await whisper(interaction, "機器人不能加入家族。")
            return
        if (ready := self.asked.get((guild, user), 0) + PROPOSE_SECONDS) > now:
            await whisper(interaction, f"剛才已經提出過了，<t:{int(ready) + 1}:R> 可以再試。")
            return
        request = self.family.propose(guild, kind, user, member.id, now)
        self.asked[guild, user] = now
        text = f"<@{user}> 向 <@{member.id}> 求婚！\n\n你願意嗎？" if kind == MARRY else f"<@{user}> 想領養 <@{member.id}>，當你的家長。\n\n你願意嗎？"
        embed = discord.Embed(title="💍 求婚" if kind == MARRY else "🍼 領養", color=PINK, description=(
            f"{text}\n\n答應後由 <@{user}> 付 {PRICES[kind]:,} 元。<t:{request.expires}:R> 失效。"
        ))
        view = discord.ui.View(timeout=None)
        for act in ANSWERS:
            view.add_item(Answer(act, request.id))
        await interaction.response.send_message(
            member.mention, embed=embed, view=view, allowed_mentions=discord.AllowedMentions(users=[discord.Object(member.id)])
        )

    def result(self, request: Request) -> discord.Embed:
        a, b = f"<@{request.sender}>", f"<@{request.target}>"
        if request.kind == MARRY:
            return discord.Embed(title="💒 新婚快樂", description=f"{a} 和 {b} 結婚了！", color=PINK)
        return discord.Embed(title="👨‍👩‍👧 歡迎新成員", description=f"{b} 成為 {a} 的孩子了！", color=PINK)

    async def answer(self, interaction: discord.Interaction, act: str, request_id: int) -> None:
        now, user = int(time.time()), interaction.user.id
        request = self.family.request(request_id, now)
        if request is None:
            await interaction.response.edit_message(content=None, embed=discord.Embed(description="⌛ 這個請求已經失效了。", color=0x95A5A6), view=None)
            return
        if user != (request.sender if act == "withdraw" else request.target):
            await whisper(interaction, "只有提出的人可以收回。" if act == "withdraw" else "這不是給你的。")
            return
        try:
            if act == "accept":
                self.family.accept(request_id, user, now)
                embed = self.result(request)
            else:
                self.family.cancel(request_id, user, now)
                what = f"<@{request.target}> 拒絕了 <@{request.sender}> 的{request.kind}" if act == "decline" else f"<@{request.sender}> 收回了{request.kind}"
                embed = discord.Embed(description=f"{ANSWERS[act][1]} {what}", color=0x95A5A6)
        except UserError as error:
            await whisper(interaction, str(error))
            return
        await interaction.response.edit_message(content=None, embed=embed, view=None)
        if act == "accept":
            if request.kind == MARRY:
                await self.give_role(interaction.guild, [request.sender, request.target], True)
            await self.announce(interaction.guild, embed, interaction.channel_id)

    # ---------- 指令 ----------
    @app_commands.command(name="資料", description="查看自己或其他成員的配偶、家長與孩子")
    @app_commands.rename(member="成員")
    @app_commands.describe(member="不填則查看自己")
    async def profile(self, interaction: discord.Interaction, member: discord.Member | None = None):
        who = member or interaction.user
        await interaction.response.send_message(embed=self.profile_embed(interaction.guild_id, who))

    def profile_embed(self, guild: int, who: discord.Member) -> discord.Embed:
        ties, married = self.family.ties(guild), self.family.partner(guild, who.id)
        embed = discord.Embed(title=f"👪 {discord.utils.escape_markdown(who.display_name)} 的家族", color=PINK)
        embed.add_field(name="💍 配偶", value=f"<@{married[0]}>（<t:{married[1]}:D> 結婚）" if married else "單身", inline=False)
        parent = ties.parent(who.id)
        embed.add_field(name="🧓 家長", value=people([x for x in (parent, ties.partner(parent)) if x]), inline=False)
        embed.add_field(name="👫 兄弟姊妹", value=people(ties.siblings(who.id)), inline=False)
        embed.add_field(name="🍼 孩子", value=people(ties.household(who.id)), inline=False)
        return embed

    @app_commands.command(name="家譜", description="畫出上下兩代的家譜圖")
    @app_commands.rename(member="成員")
    @app_commands.describe(member="不填則查看自己")
    async def tree(self, interaction: discord.Interaction, member: discord.Member | None = None):
        who = member or interaction.user
        if font() is None:
            log.warning("找不到中文字型，請安裝 Noto Sans CJK 才能畫家譜圖")
            await interaction.response.send_message(embed=self.profile_embed(interaction.guild_id, who))
            return
        await interaction.response.defer()
        ties = self.family.ties(interaction.guild_id)
        limit = asyncio.Semaphore(8)

        async def load(user: int) -> tuple[int, Person]:
            async with limit:
                found = who if user == who.id else await self.member(interaction.guild, user)
                if found is None:
                    return user, Person("已離開")
                try:
                    return user, Person(found.display_name, await found.display_avatar.replace(size=128, format="png").read())
                except (discord.DiscordException, ValueError):
                    return user, Person(found.display_name)

        found = dict(await asyncio.gather(*(load(u) for u in members(ties, who.id))))
        image = await asyncio.to_thread(draw_tree, ties, who.id, found)
        embed = discord.Embed(title=f"🌳 {discord.utils.escape_markdown(who.display_name)} 的家譜", color=PINK)
        if len(found) == 1:
            embed.description = "目前只有一個人，用 `/家族 求婚` 或 `/家族 領養` 建立家庭吧。"
        await interaction.followup.send(embed=embed.set_image(url="attachment://tree.png"), file=discord.File(io.BytesIO(image), "tree.png"))

    @app_commands.command(name="求婚", description=f"向成員求婚，對方答應後付 {PRICES[MARRY]:,} 元，婚後簽到多 {DAILY_PERCENT}%")
    @app_commands.rename(member="成員")
    async def marry(self, interaction: discord.Interaction, member: discord.Member):
        await self.propose(interaction, MARRY, member)

    @app_commands.command(name="領養", description=f"邀請成員當你的孩子，對方答應後付 {PRICES[ADOPT]:,} 元，最多 {MAX_CHILDREN} 個")
    @app_commands.rename(member="成員")
    async def adopt(self, interaction: discord.Interaction, member: discord.Member):
        await self.propose(interaction, ADOPT, member)

    @app_commands.command(name="離婚", description=f"結束婚姻，不需要對方同意，{REMARRY} 小時內不能再婚")
    async def divorce(self, interaction: discord.Interaction):
        married = self.family.partner(interaction.guild_id, interaction.user.id)
        if married is None:
            await whisper(interaction, "你還沒有結婚。")
            return
        await interaction.response.send_message(
            f"確定要和 <@{married[0]}> 離婚嗎？你 {REMARRY} 小時內不能再婚，孩子仍然屬於原本領養的人。", view=DivorceView(self, married[0]), ephemeral=True
        )

    @app_commands.command(name="斷絕關係", description="和自己領養的孩子斷絕關係")
    @app_commands.rename(member="孩子")
    async def disown(self, interaction: discord.Interaction, member: discord.User):
        self.family.disown(interaction.guild_id, interaction.user.id, member.id)
        await interaction.response.send_message(f"📜 {interaction.user.mention} 和 <@{member.id}> 斷絕關係了")

    @app_commands.command(name="離家", description="離開自己的家長")
    async def run_away(self, interaction: discord.Interaction):
        parent = self.family.run_away(interaction.guild_id, interaction.user.id)
        await interaction.response.send_message(f"🎒 {interaction.user.mention} 離開了 <@{parent}> 的家")

    @app_commands.command(name="封鎖", description="不再收到這個人的求婚、領養和私人頻道邀請")
    @app_commands.rename(member="成員")
    async def block(self, interaction: discord.Interaction, member: discord.User):
        self.family.block(interaction.guild_id, interaction.user.id, member.id)
        await whisper(interaction, f"🚫 已封鎖 <@{member.id}>，你們之間的請求也取消了。現有的家庭關係不變。")

    @app_commands.command(name="解除封鎖", description="解除家族功能的封鎖")
    @app_commands.rename(member="成員")
    async def unblock(self, interaction: discord.Interaction, member: discord.User):
        self.family.unblock(interaction.guild_id, interaction.user.id, member.id)
        await whisper(interaction, f"✅ 已解除封鎖 <@{member.id}>")

    @app_commands.command(name="設定", description="管理員：設定公告頻道與已婚身分組，沒填的項目會關閉")
    @app_commands.rename(channel="公告頻道", role="已婚身分組")
    async def configure(self, interaction: discord.Interaction, channel: discord.TextChannel | None = None, role: discord.Role | None = None):
        if not await admin_only(interaction):
            return
        if role:
            check_role(interaction.guild, role)
        self.settings.set(interaction.guild_id, CHANNEL, str(channel.id) if channel else "")
        self.settings.set(interaction.guild_id, ROLE, str(role.id) if role else "")
        await whisper(interaction, f"📣 公告頻道：{channel.mention if channel else '關閉'}\n💍 已婚身分組：{f'{role.mention}，之後結婚的人會自動獲得' if role else '關閉'}")


async def setup(bot):
    await bot.add_cog(FamilyCog(bot))
